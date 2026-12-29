"""The UniFi OS Server pin updater: firmware API parsing and pin rewriting."""

import io
import json
import re
import tarfile
import zipfile

import pytest
from conftest import REPO_ROOT

from unifi_containers import pins as pinfile
from unifi_containers.updaters import uos as updater


def record(version, url, sha, platform, channel="release"):
    return {
        "version": version,
        "platform": platform,
        "channel": channel,
        "sha256_checksum": sha,
        "_links": {"data": {"href": url}},
    }


def api_response(version, url, sha, platform="linux-x64"):
    """One real record, wrapped in decoys.

    The API answers a single `product` filter with every platform and channel it
    has, and returns them in no useful order — so a reader that takes entry zero
    picks up whatever happens to be first. The decoys make that fail here rather
    than in a release.
    """
    other = "linux-arm64" if platform == "linux-x64" else "linux-x64"
    return json.dumps(
        {
            "_embedded": {
                "firmware": [
                    record("v9.9.9", "https://x/beta", "f" * 64, platform, "beta-public"),
                    record("v9.9.9", "https://x/other-platform", "e" * 64, other),
                    record(version, url, sha, platform),
                    record("v9.9.9", "https://x/doc", "d" * 64, "document"),
                ]
            }
        }
    ).encode()


AMD64 = api_response(
    "v5.2.0", "https://fw-download.ubnt.com/data/unifi-os-server/x64-520", "a" * 64
)
ARM64 = api_response(
    "v5.2.0",
    "https://fw-download.ubnt.com/data/unifi-os-server/arm64-520",
    "b" * 64,
    platform="linux-arm64",
)
ARM64_OLD = api_response(
    "v5.1.21",
    "https://fw-download.ubnt.com/data/unifi-os-server/arm64-old",
    "c" * 64,
    platform="linux-arm64",
)

PINS = """# comment
UOS_VERSION=5.1.21
UOS_URL_AMD64=https://fw-download.ubnt.com/data/unifi-os-server/old-x64
UOS_SHA256_AMD64=1111111111111111111111111111111111111111111111111111111111111111
UOS_URL_ARM64=https://fw-download.ubnt.com/data/unifi-os-server/old-arm64
UOS_SHA256_ARM64=2222222222222222222222222222222222222222222222222222222222222222
"""

README = """# unifi-containers
| Image | Version | Release notes |
|---|---|---|
| `ghcr.io/oddparts/unifi-network` | 10.4.57 | [Release notes](https://x) |
| `ghcr.io/oddparts/unifi-os-server:network10` | 5.1.21 | [Release notes](https://old) |
| `ghcr.io/oddparts/unifi-os-server:network11` | 6.0.21 | [Release notes](https://old) |
"""


def test_parse_release():
    rel = updater.parse_release(AMD64, "linux-x64")
    assert rel.version == "5.2.0"  # v-prefix stripped
    assert rel.url == "https://fw-download.ubnt.com/data/unifi-os-server/x64-520"
    assert rel.sha256 == "a" * 64


def test_rewrite_pins_roundtrip():
    new = updater.rewrite_pins(
        PINS,
        version="5.2.0",
        amd64=updater.parse_release(AMD64, "linux-x64"),
        arm64=updater.parse_release(ARM64, "linux-arm64"),
    )
    pins = pinfile.env_values(new)
    assert pins["UOS_VERSION"] == "5.2.0"
    assert pins["UOS_URL_AMD64"].endswith("x64-520")
    assert pins["UOS_SHA256_AMD64"] == "a" * 64
    assert pins["UOS_SHA256_ARM64"] == "b" * 64
    assert new.startswith("# comment")  # comments preserved


def test_version_mismatch_raises():
    with pytest.raises(RuntimeError, match="mismatch"):
        updater.check_versions_match(
            updater.parse_release(AMD64, "linux-x64"),
            updater.parse_release(ARM64_OLD, "linux-arm64"),
        )


def test_rewrite_readme_row_targets_os_row_only():
    new = updater.rewrite_readme(README, "5.2.0", "https://new")
    assert (
        "| `ghcr.io/oddparts/unifi-os-server:network10` | 5.2.0 | [Release notes](https://new) |"
        in new
    )
    assert "| `ghcr.io/oddparts/unifi-network` | 10.4.57 | [Release notes](https://x) |" in new
    # The network11 lane is pinned by hand, and so is its row.
    assert (
        "| `ghcr.io/oddparts/unifi-os-server:network11` | 6.0.21 | [Release notes](https://old) |"
        in new
    )


def test_the_real_readme_has_the_row_the_updater_rewrites():
    readme = (REPO_ROOT / "README.md").read_text()
    assert len(updater.README_ROW_RE.findall(readme)) == 1


def test_parse_release_names_what_it_did_find():
    # The old reader took entry zero on faith. When the asked-for build is absent
    # the error has to say what was there, or an empty channel reads as "no
    # update" — which is how the emptied apt index cost an afternoon.
    payload = json.dumps(
        {"_embedded": {"firmware": [record("v1.0.0", "https://x", "a" * 64, "document")]}}
    ).encode()
    with pytest.raises(RuntimeError, match="release/linux-x64"):
        updater.parse_release(payload, "linux-x64")


def test_parse_release_will_not_take_a_beta_build():
    payload = json.dumps(
        {
            "_embedded": {
                "firmware": [
                    record("v9.9.9", "https://x/beta", "f" * 64, "linux-x64", "beta-public")
                ]
            }
        }
    ).encode()
    with pytest.raises(RuntimeError, match="saw: beta-public/linux-x64"):
        updater.parse_release(payload, "linux-x64")


APP_PAYLOAD = json.dumps(
    {
        "_embedded": {
            "firmware": [
                record("v11.9.9", "https://x/beta", "f" * 64, "uos-deb13-amd64", "beta-public"),
                record("v10.6.109-36013-1", "https://x/deb11", "a" * 64, "uos-deb11-amd64"),
                dict(
                    record("v11.1.61-38169-1", "https://x/amd.deb", "b" * 64, "uos-deb13-amd64"),
                    created="2026-12-02T10:00:00Z",
                ),
                record("v11.1.61-38169-1", "https://x/arm.deb", "b" * 64, "uos-deb13-arm64"),
            ]
        }
    }
).encode()


def test_parse_app_release_reads_the_uos_deb13_pair():
    release = updater.parse_app_release(APP_PAYLOAD, updater.NETWORK11_PLATFORMS)
    assert release.version == "11.1.61-38169-1"
    assert release.url == "https://x/amd.deb"
    assert release.created == "2026-12-02T10:00:00Z"


def test_parse_app_release_requires_both_platforms():
    one_sided = json.dumps(
        {
            "_embedded": {
                "firmware": [record("v11.1.61-38169-1", "https://x", "a" * 64, "uos-deb13-amd64")]
            }
        }
    ).encode()
    with pytest.raises(RuntimeError, match="uos-deb13-arm64"):
        updater.parse_app_release(one_sided, updater.NETWORK11_PLATFORMS)


def test_parse_app_release_rejects_a_platform_disagreement():
    torn = json.dumps(
        {
            "_embedded": {
                "firmware": [
                    record("v11.1.61-38169-1", "https://x/a", "a" * 64, "uos-deb13-amd64"),
                    record("v11.1.62-38200-1", "https://x/b", "b" * 64, "uos-deb13-arm64"),
                ]
            }
        }
    ).encode()
    with pytest.raises(RuntimeError, match="disagree"):
        updater.parse_app_release(torn, updater.NETWORK11_PLATFORMS)


def test_parse_app_release_rejects_a_per_arch_deb():
    payload = json.loads(APP_PAYLOAD)
    payload["_embedded"]["firmware"][-1]["sha256_checksum"] = "c" * 64
    with pytest.raises(RuntimeError, match="different files"):
        updater.parse_app_release(json.dumps(payload).encode(), updater.NETWORK11_PLATFORMS)


def test_verify_refuses_a_network11_pin_whose_url_is_another_release(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "url_exists", lambda url: True)
    pins = open(updater.NETWORK11_PINS).read()
    (tmp_path / "unifi-os").mkdir()
    path = tmp_path / updater.NETWORK11_PINS
    path.write_text(pins)
    assert updater.verify(tmp_path, updater.NETWORK11_PINS) == 0
    path.write_text(re.sub(r"(?m)^UOS_APP_VERSION=.*$", "UOS_APP_VERSION=11.9.9-1-1", pins))
    assert updater.verify(tmp_path, updater.NETWORK11_PINS) == 1


def test_app_version_moved():
    assert not updater.app_version_moved("10.6.101-35991-1", "10.6.101-35991-1")
    assert updater.app_version_moved("10.5.67-35187-1", "10.6.101-35991-1")
    assert updater.app_version_moved("", "10.6.101-35991-1")  # pin not yet present
    # a repackage of the same upstream is forward motion, like a console sees it
    assert updater.app_version_moved("10.6.101-35991-1", "10.6.101-35992-1")
    # the release channel never goes backwards; a lower upstream is a torn read
    assert not updater.app_version_moved("10.6.101-35991-1", "10.5.67-35187-1")


# --- the network10 lane: the app pin is whatever the installer bundles -

STATUS = """Package: uos
Status: install ok installed
Version: 6.0.7

Package: unifi
Status: install ok installed
Architecture: all
Version: 10.6.109-36013-1
Depends: temurin-25-jre
 | openjdk-25-jre

Package: unifi-old
Status: deinstall ok config-files
Version: 9.0.0
"""


def installer(status=STATUS, name="trixie.dpkg.status"):
    """An installer the way Ubiquiti ships one: an executable with a zip appended."""
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("image.tar", b"not really an image")
        if name:
            archive.writestr(name, status)
    return io.BytesIO(b"\x7fELF" + b"\0" * 4092 + body.getvalue())


def test_bundled_app_version_reads_the_installers_dpkg_status():
    assert updater.bundled_app_version(installer()) == "10.6.109-36013-1"


def test_dpkg_version_ignores_a_package_that_is_not_installed():
    assert updater.dpkg_version(STATUS, "unifi-old") is None


def test_an_installer_without_a_dpkg_status_says_what_it_has():
    with pytest.raises(RuntimeError, match="image.tar"):
        updater.bundled_app_version(installer(name=None))


def test_an_installer_without_unifi_is_refused():
    with pytest.raises(RuntimeError, match="no installed unifi"):
        updater.bundled_app_version(
            installer(status="Package: uos\nStatus: install ok installed\nVersion: 6.0.7\n")
        )


def test_the_two_installers_must_bundle_the_same_network():
    other = STATUS.replace("10.6.109-36013-1", "10.6.110-36100-1")
    files = {"amd": installer(), "arm": installer(other)}
    with pytest.raises(RuntimeError, match="different Network versions"):
        updater.bundled_app_pair("amd", "arm", opener=files.__getitem__)


def network10_repo(tmp_path, pins=PINS + "UOS_APP_VERSION=10.6.101-35991-1\n"):
    (tmp_path / "unifi-os").mkdir()
    (tmp_path / "unifi-os" / "pins-network10.env").write_text(pins)
    (tmp_path / "README.md").write_text(README)
    return tmp_path


def fake_fetch(responses):
    def fetch(url):
        for key, payload in responses.items():
            if key in url:
                return payload
        raise AssertionError(f"unexpected fetch {url}")

    return fetch


def test_a_new_uos_release_moves_the_app_pin_to_what_it_bundles(tmp_path, monkeypatch):
    repo = network10_repo(tmp_path)
    answers = iter([AMD64, ARM64])
    monkeypatch.setattr(updater, "fetch", lambda url: next(answers))
    opened = []

    def opener(url):
        opened.append(url)
        return installer()

    assert updater.bump(write=True, repo_root=repo, opener=opener) == "5.2.0"
    pins = pinfile.env_values((repo / "unifi-os" / "pins-network10.env").read_text())
    assert pins["UOS_VERSION"] == "5.2.0"
    assert pins["UOS_APP_VERSION"] == "10.6.109-36013-1"
    assert opened == [
        "https://fw-download.ubnt.com/data/unifi-os-server/x64-520",
        "https://fw-download.ubnt.com/data/unifi-os-server/arm64-520",
    ]


def test_the_network10_lane_does_not_track_a_network_channel(tmp_path, monkeypatch):
    # Same UOS release: nothing moves, whatever Network has published, and
    # neither the Network channel nor the installers are read.
    current = PINS.replace("5.1.21", "5.2.0") + "UOS_APP_VERSION=10.6.101-35991-1\n"
    repo = network10_repo(tmp_path, current)
    answers = iter([AMD64, ARM64])
    monkeypatch.setattr(updater, "fetch", lambda url: next(answers))

    def opener(url):
        raise AssertionError("read an installer for an unchanged UOS release")

    assert updater.bump(write=True, repo_root=repo, opener=opener) is None
    assert (repo / "unifi-os" / "pins-network10.env").read_text() == current


# --- the network11 lane's Network tracker ------------------------------

NETWORK11_PINS = """UOS_VERSION=6.0.21
UOS_APP_VERSION=11.0.104-37279-1
UOS_APP_URL=https://x/old.deb
UOS_APP_TRIAGED={triaged}
UOS_UPGRADE_FROM_APP_VERSION=10.6.109-36013-1
"""


def network11_repo(tmp_path, triaged):
    (tmp_path / "unifi-os").mkdir()
    (tmp_path / "unifi-os" / "pins-network11.env").write_text(
        NETWORK11_PINS.format(triaged=triaged)
    )
    return tmp_path


def test_a_triaged_release_is_not_proposed_again(tmp_path, monkeypatch):
    # 11.1.61 is the planned move: the tracker must not open a competing PR.
    repo = network11_repo(tmp_path, "11.1.61-38169-1")
    monkeypatch.setattr(updater, "fetch", lambda url: APP_PAYLOAD)
    assert updater.bump_network11_app(write=True, repo_root=repo) is None
    assert (
        "UOS_APP_VERSION=11.0.104-37279-1" in (repo / "unifi-os" / "pins-network11.env").read_text()
    )


def test_a_newer_release_moves_the_pin_and_the_triaged_mark(tmp_path, monkeypatch):
    repo = network11_repo(tmp_path, "11.0.104-37279-1")
    monkeypatch.setattr(updater, "fetch", lambda url: APP_PAYLOAD)
    assert updater.bump_network11_app(write=True, repo_root=repo) == "11.1.61-38169-1"
    pins = pinfile.env_values((repo / "unifi-os" / "pins-network11.env").read_text())
    assert pins["UOS_APP_VERSION"] == "11.1.61-38169-1"
    assert pins["UOS_APP_TRIAGED"] == "11.1.61-38169-1"
    assert pins["UOS_APP_URL"] == "https://x/amd.deb"
    # the base it runs on is a separate, deliberate decision
    assert pins["UOS_VERSION"] == "6.0.21"


def test_the_real_network11_pins_do_not_propose_11_1_61():
    # What tonight's run would do against today's channel.
    pins = pinfile.env_values(open(updater.NETWORK11_PINS).read())
    assert not updater.app_version_moved(pins["UOS_APP_TRIAGED"], "11.1.61-38169-1")


CONTROL = """Package: unifi
Version: 11.1.61-38169-1
Depends: binutils, curl,
 unifi-matter-controller (= 1.0.3),
 temurin-25-jre (>= 25.0.5)
Description: Ubiquiti UniFi OS Network server
"""


def deb(control=CONTROL):
    """A .deb with its control member, and a data member the reader must not need."""
    tar_bytes = io.BytesIO()
    with tarfile.open(fileobj=tar_bytes, mode="w:xz") as tar:
        info = tarfile.TarInfo("./control")
        info.size = len(control.encode())
        tar.addfile(info, io.BytesIO(control.encode()))

    def member(name, data):
        header = f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
        return header + data + (b"\n" if len(data) % 2 else b"")

    return io.BytesIO(
        b"!<arch>\n"
        + member("debian-binary", b"2.0\n")
        + member("control.tar.xz", tar_bytes.getvalue())
        + member("data.tar.xz", b"x" * 31)
    )


def test_deb_control_reads_the_control_file_from_the_head():
    assert updater.control_field(updater.deb_control(deb()), "Depends") == (
        "binutils, curl, unifi-matter-controller (= 1.0.3), temurin-25-jre (>= 25.0.5)"
    )


def test_the_pr_body_carries_the_date_and_the_dependencies(monkeypatch):
    monkeypatch.setattr(updater, "fetch", lambda url: APP_PAYLOAD)
    body = updater.network11_pr_body("11.1.61-38169-1", opener=lambda url: deb())
    assert "published 2026-12-02T10:00:00Z" in body
    assert "- unifi-matter-controller (= 1.0.3)" in body
    assert "does not merge or tag on its own" in body


def test_an_unreadable_package_still_yields_a_body(monkeypatch):
    monkeypatch.setattr(updater, "fetch", lambda url: APP_PAYLOAD)

    def opener(url):
        raise OSError("connection reset")

    body = updater.network11_pr_body("11.1.61-38169-1", opener=opener)
    assert "could not be read: connection reset" in body


# --- the network10 lane stays on Network 10 ---------------------------


def test_an_installer_bundling_network_11_freezes_the_network10_lane(tmp_path, monkeypatch, capsys):
    repo = network10_repo(tmp_path)
    before = (repo / "unifi-os" / "pins-network10.env").read_text()
    answers = iter([AMD64, ARM64])
    monkeypatch.setattr(updater, "fetch", lambda url: next(answers))
    monkeypatch.setattr(updater, "bundled_app_pair", lambda *a, **k: "11.1.61-38169-1")

    assert updater.bump(write=True, repo_root=repo) is None
    assert (repo / "unifi-os" / "pins-network10.env").read_text() == before
    assert "Network 10 only" in capsys.readouterr().err


def test_verify_refuses_a_network11_app_in_the_network10_pins(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(updater, "url_exists", lambda url: True)
    (tmp_path / "unifi-os").mkdir()
    path = tmp_path / updater.PINS
    pins = (REPO_ROOT / updater.PINS).read_text()
    path.write_text(pins)
    assert updater.verify(tmp_path) == 0
    path.write_text(re.sub(r"(?m)^UOS_APP_VERSION=.*$", "UOS_APP_VERSION=11.1.61-38169-1", pins))
    assert updater.verify(tmp_path) == 1
    assert "Network 10 only" in capsys.readouterr().err
