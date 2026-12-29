"""A real image refuses a volume it cannot run. Both refusals exit before systemd."""

import uuid

import docker
import pytest

from unifi_containers import testing
from unifi_runtime.entrypoint import uos

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

VERSION_FILE = f"/unifi/app/{uos.APP_VERSION_FILE}"
OLD_APP = f"mkdir -p $(dirname {VERSION_FILE}) && echo 1.0.0 > {VERSION_FILE}"


@pytest.mark.parametrize(
    "prepare,message",
    [
        (OLD_APP, "older than this image's"),
        (f"touch {uos.FIRST_COPY_MARKER}", "did not finish"),
    ],
    ids=["older-volume", "partial-first-copy"],
)
def test_the_boot_refuses_the_volume(prepare, message):
    client = docker.from_env()
    volume = client.volumes.create(f"guard-{uuid.uuid4().hex}")
    mount = {volume.name: {"bind": "/unifi", "mode": "rw"}}
    container = None
    try:
        client.containers.run(
            testing.UOS_IMAGE or testing.UOS_SEEDED_IMAGE,
            ["-c", prepare],
            entrypoint="/bin/sh",
            volumes=mount,
            remove=True,
        )
        container = client.containers.run(
            testing.UOS_IMAGE or testing.UOS_SEEDED_IMAGE, volumes=mount, detach=True
        )
        assert container.wait(timeout=120)["StatusCode"] == 1
        assert message in container.logs().decode()
    finally:
        if container:
            container.remove(force=True)
        volume.remove(force=True)
