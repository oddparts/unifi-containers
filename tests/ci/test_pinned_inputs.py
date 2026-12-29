"""The build's inputs stay pinned: the base image, uv, and MongoDB's signing key."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = (ROOT / "network" / "docker-build.sh").read_text()
CHECK_KEY = re.search(r"^check_key\(\) \{\n.*?^\}\n", BUILD, re.M | re.S).group(0)


def test_the_network_base_image_is_pinned_by_digest():
    dockerfile = (ROOT / "network" / "Dockerfile").read_text()
    assert re.search(r"^FROM ubuntu:24\.04@sha256:[0-9a-f]{64}$", dockerfile, re.M)


@pytest.mark.parametrize(
    "path", sorted((ROOT / ".github" / "workflows").glob("*.yml")), ids=lambda p: p.name
)
def test_no_workflow_installs_an_unpinned_uv(path):
    text = path.read_text()
    assert "astral.sh/uv/install.sh" not in text
    assert text.count("astral-sh/setup-uv@") == text.count("version: ${{ env.UV_VERSION }}")


def gpg(home, *args):
    env = dict(os.environ, GNUPGHOME=str(home))
    return subprocess.run(
        ["gpg", "--batch", *args], env=env, capture_output=True, check=True
    ).stdout


def make_key(home, name):
    """A throwaway key: (its exported public key, its fingerprint)."""
    gpg(home, "--passphrase", "", "--quick-gen-key", name, "ed25519", "sign", "never")
    listing = gpg(home, "--with-colons", "--list-keys", name).decode()
    fingerprint = re.search(r"^fpr:+([0-9A-F]{40}):", listing, re.M).group(1)
    return gpg(home, "--armor", "--export", name), fingerprint


def check_key(home, keys, fingerprint):
    path = home / "key.asc"
    path.write_bytes(keys)
    return subprocess.run(
        ["bash", "-c", f'{CHECK_KEY}check_key "$1" "$2"', "bash", str(path), fingerprint],
        env=dict(os.environ, GNUPGHOME=str(home)),
        capture_output=True,
    ).returncode


def test_only_the_pinned_signing_key_is_accepted(tmp_path):
    tmp_path.chmod(0o700)
    pinned, fingerprint = make_key(tmp_path, "pinned")
    other, _ = make_key(tmp_path, "other")
    assert check_key(tmp_path, pinned, fingerprint) == 0
    assert check_key(tmp_path, other, fingerprint) == 1
    assert check_key(tmp_path, pinned + other, fingerprint) == 1
    assert check_key(tmp_path, b"<html>not a key</html>", fingerprint) != 0
