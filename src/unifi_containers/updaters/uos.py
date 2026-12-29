"""Discover UniFi OS Server and Network releases and update the pins.

The network10 lane: queries the Ubiquiti firmware API for both installer
platforms, requires their versions to match, and rewrites
unifi-os/pins-network10.env plus the README row. The API supplies sha256
checksums. The Network app pin follows whatever the new installer bundles,
read out of the installer over HTTP ranges rather than downloaded.

The network11 lane's Network tracker: watches UniFi's uos-deb13 Network
channel and moves unifi-os/pins-network11.env's app pin when a release newer
than the last one triaged appears. That bump is a proposal, not an automatic
release.
"""

import io
import json
import re
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from packaging.version import Version

from unifi_containers import pins as pinfile
from unifi_containers.download import fetch, open_ranged, url_exists

API = "https://fw-update.ubnt.com/api/firmware-latest"
PINS = pinfile.UOS_NETWORK10_PINS
NETWORK11_PINS = pinfile.UOS_NETWORK11_PINS
README = "README.md"
RELEASES_URL = "https://community.ui.com/releases"

README_ROW_RE = re.compile(
    r"^\| `ghcr\.io/oddparts/unifi-os-server:network10` \| \S+ \| \[Release notes\]\([^)]*\) \|$",
    re.MULTILINE,
)


@dataclass
class Release:
    version: str  # bare X.Y.Z (v-prefix stripped)
    url: str
    sha256: str


#: One filter, then match in python. Stacking `filter=` params does not AND them
#: — asking for product+platform+channel together returns a single plausible-
#: looking record of the wrong version, so the answer has to be checked rather
#: than taken from position 0.
def api_url(platform: str) -> str:
    return f"{API}?filter=eq~~product~~unifi-os-server"


def parse_release(payload: bytes, platform: str, channel: str = "release") -> Release:
    """The `channel`/`platform` build of unifi-os-server, or raise saying what was there."""
    fw = json.loads(payload)["_embedded"]["firmware"]
    matched = [f for f in fw if f.get("platform") == platform and f.get("channel") == channel]
    if not matched:
        seen = sorted({f"{f.get('channel')}/{f.get('platform')}" for f in fw})
        raise RuntimeError(
            f"the firmware API listed no {channel}/{platform} build of "
            f"unifi-os-server, so its version is unknown (saw: {', '.join(seen) or 'nothing'})"
        )
    entry = matched[0]
    return Release(
        version=entry["version"].lstrip("v"),
        url=entry["_links"]["data"]["href"],
        sha256=entry["sha256_checksum"],
    )


#: Network as UniFi OS's own updater fetches it: product `unifi`, one record per
#: platform. uos-deb13 is UniFi OS 6 (Debian 13), the only platform Network 11
#: ships for. Both arches publish the same artifact; requiring them to agree
#: catches a mid-publish read the same way the UOS-version pair below does.
APP_PRODUCT_URL = f"{API}?filter=eq~~product~~unifi"
NETWORK11_PLATFORMS = ("uos-deb13-amd64", "uos-deb13-arm64")


@dataclass
class AppRelease:
    version: str  # full dpkg version, e.g. 11.1.61-38169-1
    url: str  # the amd64 deb
    created: str  # when the firmware API says it was published


def parse_app_release(payload: bytes, platforms, channel: str = "release") -> AppRelease:
    """The `channel` release of Network on `platforms`, which must be one file."""
    fw = json.loads(payload)["_embedded"]["firmware"]
    found = []
    for platform in platforms:
        matched = [f for f in fw if f.get("platform") == platform and f.get("channel") == channel]
        if not matched:
            seen = sorted({f"{f.get('channel')}/{f.get('platform')}" for f in fw})
            raise RuntimeError(
                f"the firmware API listed no {channel}/{platform} build of "
                f"Network (saw: {', '.join(seen) or 'nothing'})"
            )
        found.append(matched[0])
    versions = sorted({f["version"].lstrip("v") for f in found})
    if len(versions) != 1:
        raise RuntimeError(f"{'/'.join(platforms)} versions disagree: {versions}")
    # The lane pins one deb URL for both arches.
    if len({f["sha256_checksum"] for f in found}) != 1:
        raise RuntimeError(f"{'/'.join(platforms)} publish different files of {versions[0]}")
    return AppRelease(
        version=versions[0],
        url=found[0]["_links"]["data"]["href"],
        created=str(found[0].get("created", "unknown")),
    )


#: The installer's own record of what its image ships, a member of the zip
#: appended to it beside image.tar: "<debian codename>.dpkg.status", trixie on
#: UniFi OS 6.
STATUS_SUFFIX = ".dpkg.status"


def dpkg_version(status: str, package: str) -> Optional[str]:
    """The installed version of `package` in a dpkg status file, or None."""
    for stanza in status.split("\n\n"):
        fields = dict(
            line.split(": ", 1)
            for line in stanza.splitlines()
            if ": " in line and not line.startswith((" ", "\t"))
        )
        if fields.get("Package") == package and fields.get("Status", "").endswith(" installed"):
            return fields.get("Version")
    return None


def bundled_app_version(installer) -> str:
    """The Network version a UniFi OS installer ships, from its dpkg status."""
    with zipfile.ZipFile(installer) as archive:
        names = [n for n in archive.namelist() if n.endswith(STATUS_SUFFIX)]
        if len(names) != 1:
            raise RuntimeError(
                f"expected one *{STATUS_SUFFIX} in the installer, found {names or 'none'} "
                f"— format drift? members: {', '.join(archive.namelist()[:12])}"
            )
        status = archive.read(names[0]).decode("utf-8", "replace")
    version = dpkg_version(status, "unifi")
    if not version:
        raise RuntimeError(f"the installer's {names[0]} lists no installed unifi package")
    return version


def bundled_app_pair(amd64_url: str, arm64_url: str, opener=open_ranged) -> str:
    """The Network version both installers bundle. They must agree."""
    versions = {}
    for arch, url in (("amd64", amd64_url), ("arm64", arm64_url)):
        with opener(url) as installer:
            versions[arch] = bundled_app_version(installer)
    if versions["amd64"] != versions["arm64"]:
        raise RuntimeError(f"the installers bundle different Network versions: {versions}")
    return versions["amd64"]


def deb_control(deb) -> str:
    """The control file of a .deb, reading only the ar members before data.tar."""
    if deb.read(8) != b"!<arch>\n":
        raise RuntimeError("not a Debian package (no ar magic)")
    while True:
        header = deb.read(60)
        if len(header) < 60:
            raise RuntimeError("no control.tar member in the package")
        name = header[:16].decode().strip().rstrip("/")
        size = int(header[48:58])
        if name.startswith("control.tar"):
            with tarfile.open(fileobj=io.BytesIO(deb.read(size))) as tar:
                member = tar.extractfile("./control")
                if member is None:
                    raise RuntimeError(f"{name} has no ./control")
                return member.read().decode("utf-8", "replace")
        deb.seek(size + size % 2, io.SEEK_CUR)


def control_field(control: str, field: str) -> Optional[str]:
    """One field of a control file, continuation lines folded back in."""
    lines = control.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"{field}:"):
            value = [line.split(":", 1)[1].strip()]
            for more in lines[i + 1 :]:
                if not more.startswith((" ", "\t")):
                    break
                value.append(more.strip())
            return " ".join(v for v in value if v)
    return None


def check_versions_match(amd64: Release, arm64: Release) -> None:
    if amd64.version != arm64.version:
        raise RuntimeError(
            f"platform version mismatch: amd64={amd64.version} arm64={arm64.version}"
        )


def _sub_pin(text: str, key: str, value: str) -> str:
    new, n = re.subn(rf"^{key}=.*$", f"{key}={value}", text, count=1, flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError(f"failed to rewrite {key} in the pins")
    return new


def rewrite_pins(text: str, version: str, amd64: Release, arm64: Release) -> str:
    text = _sub_pin(text, "UOS_VERSION", version)
    text = _sub_pin(text, "UOS_URL_AMD64", amd64.url)
    text = _sub_pin(text, "UOS_SHA256_AMD64", amd64.sha256)
    text = _sub_pin(text, "UOS_URL_ARM64", arm64.url)
    text = _sub_pin(text, "UOS_SHA256_ARM64", arm64.sha256)
    return text


def rewrite_readme(text: str, version: str, link: str) -> str:
    row = f"| `ghcr.io/oddparts/unifi-os-server:network10` | {version} | [Release notes]({link}) |"
    text, n = README_ROW_RE.subn(row, text, count=1)
    if n != 1:
        raise RuntimeError("failed to rewrite README unifi-os-server:network10 row")
    return text


def app_version_moved(current: str, latest: str) -> bool:
    """Whether the app pin should move to `latest`.

    Full dpkg versions (10.6.101-35991-1) don't parse as PEP 440, so compare
    the upstream X.Y.Z part properly and treat any change at an equal or newer
    upstream as forward motion — the release channel only ever advances, and a
    same-version repackage is exactly what a console would install.
    """
    if latest == current:
        return False
    if not current:
        return True
    return Version(latest.split("-")[0]) >= Version(current.split("-")[0])


def bump(write=False, repo_root=Path("."), opener=open_ranged):
    """Move the network10 lane to a newer UniFi OS release, and its app pin with it.

    The app pin is whatever the new installer bundles: the lane ships UniFi OS
    as it comes and does not track a separate Network channel. Returns the
    new UOS version, or None when the pin is current.
    """
    pins_path = repo_root / PINS
    readme_path = repo_root / README
    current = pinfile.env_values(pins_path.read_text())["UOS_VERSION"]
    amd64 = parse_release(fetch(api_url("linux-x64")), "linux-x64")
    arm64 = parse_release(fetch(api_url("linux-arm64")), "linux-arm64")
    check_versions_match(amd64, arm64)
    if not Version(amd64.version) > Version(current):
        return None
    app = bundled_app_pair(amd64.url, arm64.url, opener=opener)
    refused = pinfile.wrong_major("uos-network10", app)
    if refused:
        # Not a failure: the lane stays on its last 10.x release from here on.
        print(f"UniFi OS {amd64.version} stays unpinned: {refused}", file=sys.stderr)
        return None
    if write:
        text = rewrite_pins(pins_path.read_text(), amd64.version, amd64, arm64)
        pins_path.write_text(_sub_pin(text, "UOS_APP_VERSION", app))
        readme_path.write_text(rewrite_readme(readme_path.read_text(), amd64.version, RELEASES_URL))
    return amd64.version


#: The newest Network release on the uos-deb13 channel that someone has already
#: decided about. The tracker proposes only releases newer than this, so a
#: move that is planned but not yet made does not get a second, competing PR.
TRIAGED_KEY = "UOS_APP_TRIAGED"


def bump_network11_app(write=False, repo_root=Path(".")):
    """Propose moving the network11 lane to a newer Network release.

    Returns the new app version, or None when nothing newer than the triaged
    release is on the channel.
    """
    pins_path = repo_root / NETWORK11_PINS
    pins = pinfile.env_values(pins_path.read_text())
    triaged = pins.get(TRIAGED_KEY) or pins["UOS_APP_VERSION"]
    latest = parse_app_release(fetch(APP_PRODUCT_URL), NETWORK11_PLATFORMS)
    if not app_version_moved(triaged, latest.version):
        return None
    if write:
        text = _sub_pin(pins_path.read_text(), "UOS_APP_VERSION", latest.version)
        text = _sub_pin(text, "UOS_APP_URL", latest.url)
        pins_path.write_text(_sub_pin(text, TRIAGED_KEY, latest.version))
    return latest.version


def network11_pr_body(version, opener=open_ranged):
    """What the reviewer of a Network bump needs: when it shipped, and what it pulls in."""
    release = parse_app_release(fetch(APP_PRODUCT_URL), NETWORK11_PLATFORMS)
    if release.version != version:
        published = f"the channel has since moved to {release.version}"
        depends = "not read"
    else:
        published = f"published {release.created}"
        try:
            with opener(release.url) as deb:
                depends = control_field(deb_control(deb), "Depends") or "none declared"
        except Exception as exc:  # noqa: BLE001 - the PR still opens; say why
            depends = f"could not be read: {exc}"
    deps = "\n".join(f"- {d.strip()}" for d in depends.split(",")) if "," in depends else depends
    return (
        f"Network {version} is on UniFi's uos-deb13 release channel ({published}).\n\n"
        "This moves the network11 lane's app pin. It does not merge or tag on its own: a new "
        "Network version starts a re-measure round across go-unifi, the provider and "
        "ubitofu, so it lands deliberately.\n\n"
        f"Depends:\n{deps}\n"
    )


SHA_KEYS = ("UOS_SHA256_AMD64", "UOS_SHA256_ARM64")
URL_KEYS = ("UOS_URL_AMD64", "UOS_URL_ARM64")


APP_VERSION_KEYS = ("UOS_APP_VERSION", "UOS_UPGRADE_FROM_APP_VERSION", TRIAGED_KEY)


def verify(repo_root=Path("."), pins_file=PINS):
    """Pin sanity check: fields present, sha256 hex, URLs reachable."""
    pins = pinfile.env_values((repo_root / pins_file).read_text())
    for key in ("UOS_VERSION", *SHA_KEYS, *URL_KEYS):
        if not pins.get(key):
            print(f"FAIL: {key} missing from {pins_file}", file=sys.stderr)
            return 1
    for key in SHA_KEYS:
        if not re.fullmatch(r"[0-9a-f]{64}", pins[key]):
            print(f"FAIL: {key} is not a 64-hex-digit sha256", file=sys.stderr)
            return 1
    for key in URL_KEYS:
        if not url_exists(pins[key]):
            print(f"FAIL: {key} not reachable: {pins[key]}", file=sys.stderr)
            return 1
    # UOS_APP_VERSION is required; the upgrade variant's starting app only where
    # a lane builds one.
    for key in APP_VERSION_KEYS:
        app = pins.get(key, "")
        if (app or key == "UOS_APP_VERSION") and not re.fullmatch(r"\d+\.\d+\.\d+-\d+-\d+", app):
            print(
                f"FAIL: {key} in {pins_file} is not a full dpkg version: {app!r}", file=sys.stderr
            )
            return 1
    if pins_file == PINS:
        refused = pinfile.wrong_major("uos-network10", pins["UOS_APP_VERSION"])
        if refused:
            print(f"FAIL: {pins_file}: {refused}", file=sys.stderr)
            return 1
    if pins_file == NETWORK11_PINS:
        app_url = pins.get("UOS_APP_URL", "")
        if f"-{pins['UOS_APP_VERSION']}-" not in app_url or not url_exists(app_url):
            print(
                f"FAIL: UOS_APP_URL in {pins_file} is not a reachable deb of "
                f"{pins['UOS_APP_VERSION']}: {app_url!r}",
                file=sys.stderr,
            )
            return 1
    print(f"ok: {pins_file}: {pins['UOS_VERSION']} app {pins['UOS_APP_VERSION']}")
    return 0
