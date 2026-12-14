"""A seeded console survives a unifi-core start that times out once.

Loaded builders made unifi-core's pre-start hook outlast systemd's start
timeout (go-unifi runs 3281 and 3286, run 480 here), and the console never went
healthy. This makes the first pre-start hang past the image's TimeoutStartSec on
any host, then checks that systemd kills it, restarts it, the owner seed rides
it out, and the console comes up healthy with its API key inside the window.
"""

import io
import uuid

import docker
import pytest

from unifi_containers import testing

pytestmark = [
    pytest.mark.integration,
    pytest.mark.timeout(2400),
    pytest.mark.skipif(not testing.UOS_SEEDED_IMAGE, reason="no seeded image under test"),
]

#: Prepended to the vendor's own pre-start hook, so the hang is inside the
#: step the image times. The marker lives on /run, a tmpfs, so only the first
#: attempt of this boot hangs, and it hangs past the image's TimeoutStartSec.
SLOW_ONCE = "test -e /run/slow-once || { touch /run/slow-once; sleep 600; }"
HOOK = "/usr/share/unifi-core/app/hooks/pre-start"


@pytest.fixture
def slow_once_image():
    client = docker.from_env()
    tag = f"unifi-os-server:slow-core-{uuid.uuid4().hex[:8]}"
    dockerfile = f"FROM {testing.UOS_SEEDED_IMAGE}\nRUN sed -i '1a {SLOW_ONCE}' {HOOK}\n"
    client.images.build(fileobj=io.BytesIO(dockerfile.encode()), tag=tag, rm=True)
    try:
        yield tag
    finally:
        client.images.remove(tag, force=True)


def test_a_timed_out_core_start_recovers_inside_the_health_window(slow_once_image):
    container = testing.uos_container(slow_once_image)
    with testing.booted(container, testing.UOS_STARTUP_TIMEOUT) as running:
        state = testing.exec_in(
            running, ["systemctl", "show", "unifi-core", "-p", "NRestarts,ActiveState"]
        )
        report = testing.read_file(running, "/var/log/unifi-core-pre-start.log") or ""
        key = (testing.read_file(running, testing.UOS_API_KEY_FILE) or "").strip()
    assert "ActiveState=active" in state
    assert "NRestarts=0" not in state, f"unifi-core was never restarted: {state}"
    assert key, "the console went healthy without publishing an API key"
    # The hung attempt is in the timing report, named.
    assert "killed by signal 15" in report and "sleep 600" in report, report
