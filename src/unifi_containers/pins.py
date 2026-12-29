"""What version each product pins: a Dockerfile build arg for Network, an env file for UOS."""

import io
import re
from pathlib import Path

from dotenv import dotenv_values

#: `ARG PKGURL=https://dl.ui.com/unifi/10.4.57/unifi_sysvinit_all.deb`
#:
#: Two patterns because the updater rewrites the whole line and the release gate
#: reads a version out of it. Both live here so the URL the updater writes is by
#: construction one the gate can still parse.
PKGURL_RE = re.compile(r"^ARG PKGURL=(\S+)$", re.MULTILINE)
VERSION_IN_URL_RE = re.compile(r"/unifi/(\d+\.\d+\.\d+)/")

NETWORK_DOCKERFILE = "network/Dockerfile"
#: UniFi OS with the Network its installer bundles; the updater moves it.
UOS_NETWORK10_PINS = "unifi-os/pins-network10.env"
#: UniFi OS 6 with a Network 11 chosen by hand: same image layout.
UOS_NETWORK11_PINS = "unifi-os/pins-network11.env"
UOS_PIN_FILES = {"uos-network10": UOS_NETWORK10_PINS, "uos-network11": UOS_NETWORK11_PINS}
UOS_KEY = "UOS_VERSION"
UOS_APP_KEY = "UOS_APP_VERSION"


def wrong_major(product, app):
    """Why `product` cannot ship Network `app`, or None when it can."""
    if product == "uos-network10" and not (app or "").startswith("10."):
        return f"the network10 lane publishes Network 10 only, not {app!r}"
    return None


def pkgurl_version(dockerfile_text):
    """The Network version a Dockerfile pins, or None."""
    url = PKGURL_RE.search(dockerfile_text or "")
    version = VERSION_IN_URL_RE.search(url.group(1)) if url else None
    return version.group(1) if version else None


def env_values(text):
    """Every assignment in a shell-style env file. The file stays Dockerfile-sourceable."""
    return dict(dotenv_values(stream=io.StringIO(text or "")))


def pin_file(product):
    """The repo-relative file whose content IS the product's pins, or None.

    None for network on purpose: its pins live inside the Dockerfile, where a
    comment edit is not a release. The UniFi OS lanes keep pins in dedicated
    env files, so "the file changed" and "the pins changed" are the same
    statement — which is what lets an app-only bump cut the next build without
    a manual rebuild.
    """
    if product == "network":
        return None
    if product in UOS_PIN_FILES:
        return UOS_PIN_FILES[product]
    raise ValueError(f"unknown product: {product!r}")


def pinned_version(product, repo_root="."):
    """The version `product` pins on disk, or None. Raises for an unknown product."""
    root = Path(repo_root)
    if product == "network":
        return pkgurl_version((root / NETWORK_DOCKERFILE).read_text())
    if product in UOS_PIN_FILES:
        return env_values((root / UOS_PIN_FILES[product]).read_text()).get(UOS_KEY) or None
    raise ValueError(f"unknown product: {product!r}")


def pinned_app_version(product, repo_root="."):
    """The X.Y.Z of the Network app a UniFi OS product pins, or None.

    The pin is a full dpkg version (11.1.61-38169-1); image tags carry only the
    upstream part. None for network, whose pinned version already is Network's.
    """
    if product == "network":
        return None
    if product not in UOS_PIN_FILES:
        raise ValueError(f"unknown product: {product!r}")
    app = env_values((Path(repo_root) / UOS_PIN_FILES[product]).read_text()).get(UOS_APP_KEY)
    return app.split("-")[0] if app else None
