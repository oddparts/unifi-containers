"""The unifi-core pre-start timer: the hook runs unchanged, and the report says where time went."""

import os
import signal
import subprocess
import sys
import time

import pytest

from unifi_runtime import timed_hook

STAMPED = (
    subprocess.run([timed_hook.BASH, "-c", 'test -n "$EPOCHREALTIME"'], check=False).returncode == 0
)
needs_bash5 = pytest.mark.skipif(not STAMPED, reason="this bash has no $EPOCHREALTIME")
SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src")


def hook(tmp_path, body):
    path = tmp_path / "pre-start"
    path.write_text("#!/bin/bash\n" + body)
    return str(path)


def test_the_hooks_exit_code_and_stderr_pass_through(tmp_path, monkeypatch, capsys):
    report = tmp_path / "report.log"
    monkeypatch.setattr(timed_hook, "REPORT", str(report))
    monkeypatch.setattr(timed_hook, "write", lambda text, path=str(report): report.write_text(text))
    code = timed_hook.main([hook(tmp_path, "echo complaint >&2\nexit 3\n")])
    assert code == 3
    assert "complaint" in capsys.readouterr().err
    assert "exited 3" in report.read_text()


@needs_bash5
def test_the_slowest_step_leads_the_report(tmp_path, monkeypatch):
    report = tmp_path / "report.log"
    monkeypatch.setattr(timed_hook, "write", lambda text, path=None: report.write_text(text))
    timed_hook.main([hook(tmp_path, "true\nsleep 0.3\ntrue\n")])
    lines = report.read_text().splitlines()
    assert "exited 0" in lines[0]
    assert lines[1].strip().endswith("sleep 0.3")


def test_a_kill_names_the_step_that_was_still_running():
    steps = [(100.0, "createuser unifi-core"), (101.0, "systemctl restart nginx")]
    text = timed_hook.report("pre-start", steps, 99.0, 191.0, "killed by signal 15")
    assert "still running for 90.0s: systemctl restart nginx" in text


@needs_bash5
def test_sigterm_writes_the_report_before_exiting(tmp_path):
    # What systemd's start timeout does to the real hook.
    script = hook(tmp_path, "true\nsleep 30\n")
    report = tmp_path / "report.log"
    runner = (
        "import sys; from unifi_runtime import timed_hook; "
        f"timed_hook.REPORT = {str(report)!r}; "
        "sys.exit(timed_hook.main(sys.argv[1:]))"
    )
    env = dict(os.environ, PYTHONPATH=SRC)
    proc = subprocess.Popen([sys.executable, "-c", runner, script], env=env)
    time.sleep(1)  # long enough for bash to be inside `sleep 30`
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 128 + signal.SIGTERM
    assert "still running" in report.read_text() and "sleep 30" in report.read_text()
