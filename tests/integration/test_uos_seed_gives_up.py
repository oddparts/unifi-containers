"""A seed that can never succeed stops the container, loudly, inside minutes.

Out of retries, a seeded console can never become healthy, and Docker ignores
health failures for the whole 30-minute start period: consumers waited that
out in silence (ubitofu run 2362 was killed at 70 minutes). This forces every
seed run to fail fast and checks that the container exits nonzero with the
seed's log in its own output.
"""

import io
import time
import uuid

import docker
import pytest

from unifi_containers import testing

pytestmark = [
    pytest.mark.integration,
    pytest.mark.timeout(1200),
    pytest.mark.skipif(not testing.UOS_SEEDED_IMAGE, reason="no seeded image under test"),
]

#: Every run fails at once, and retries come quickly, so the start limit is
#: reached in well under a minute of seeding.
ALWAYS_FAILS = (
    "[Service]\\n"
    "ExecStart=\\n"
    "ExecStart=/bin/sh -c 'echo forced-seed-failure >> /var/log/uos-seed-owner.log; exit 1'\\n"
    "RestartSec=2s\\n"
)
EXIT_CODE = 70
#: Boot to the first seed run, plus four quick failures, with room to spare.
DEADLINE = 600


@pytest.fixture
def failing_seed_image():
    client = docker.from_env()
    tag = f"unifi-os-server:seed-gives-up-{uuid.uuid4().hex[:8]}"
    dockerfile = (
        f"FROM {testing.UOS_SEEDED_IMAGE}\n"
        "RUN mkdir -p /etc/systemd/system/uos-seed-owner.service.d && "
        f"printf '{ALWAYS_FAILS}' > /etc/systemd/system/uos-seed-owner.service.d/zz-fail.conf\n"
    )
    client.images.build(fileobj=io.BytesIO(dockerfile.encode()), tag=tag, rm=True)
    try:
        yield tag
    finally:
        client.images.remove(tag, force=True)


def test_a_seed_out_of_retries_stops_the_container_with_its_log(failing_seed_image):
    container = testing.uos_container(failing_seed_image)
    container.start()
    try:
        wrapped = container.get_wrapped_container()
        deadline = time.monotonic() + DEADLINE
        while time.monotonic() < deadline:
            wrapped.reload()
            if wrapped.status == "exited":
                break
            time.sleep(5)
        else:
            testing.dump_boot_diagnostics(container)
            pytest.fail(f"the container was still {wrapped.status} {DEADLINE}s after start")
        logs = wrapped.logs().decode("utf-8", "replace")
        assert wrapped.attrs["State"]["ExitCode"] == EXIT_CODE, logs[-3000:]
        assert "uos-seed-owner gave up" in logs, logs[-3000:]
        assert "forced-seed-failure" in logs, logs[-3000:]
    finally:
        container.stop()
