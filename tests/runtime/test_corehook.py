"""The build-time patch to unifi-core's pre-start hook."""

import errno
import os
import shutil
import subprocess

import pytest

from unifi_runtime import corehook

#: The lines around the patched one, as the 6.0.24 hook ships them.
HOOK = """#!/bin/bash
PKG="unifi-core"
mkdir -p "/data/$PKG/config"
chown -R "$USER:$GROUP" "/data/$PKG"
chown -R "$USER:$GROUP" "/usr/share/$PKG/app/node_modules/@ubnt"
chmod 440 /etc/sudoers.d/*
"""


def test_only_the_node_modules_chown_is_replaced():
    patched = corehook.patch(HOOK)
    assert corehook.VENDOR not in patched
    assert corehook.PATCHED in patched
    # The data-volume chown is not on overlayfs and stays as the vendor wrote it.
    assert 'chown -R "$USER:$GROUP" "/data/$PKG"' in patched


@pytest.mark.parametrize("text", [HOOK.replace(corehook.VENDOR, "true"), HOOK + corehook.VENDOR])
def test_a_changed_hook_fails_the_build(text):
    with pytest.raises(ValueError, match="expected the vendor line once"):
        corehook.patch(text)


@pytest.mark.skipif(os.geteuid() != 0 or not shutil.which("bash"), reason="chown needs root")
def test_the_patched_line_still_fixes_wrong_ownership(tmp_path):
    tree = tmp_path / "usr/share/unifi-core/app/node_modules/@ubnt/pkg"
    tree.mkdir(parents=True)
    (tree / "a.js").write_text("x")
    try:
        os.chown(tree / "a.js", 1234, 1234)
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.EPERM):
            pytest.skip("user namespace cannot chown to uid 1234")
        raise
    line = corehook.PATCHED.replace("/usr/share", str(tmp_path / "usr/share"))
    subprocess.run(
        ["bash", "-c", f"PKG=unifi-core; {line}"],
        env=dict(os.environ, USER="root", GROUP=""),
        check=True,
    )
    assert (tree / "a.js").stat().st_uid == 0
