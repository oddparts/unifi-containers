"""Run a vendor shell hook under xtrace and record how long each step took.

unifi-core's ExecStartPre hook (/usr/share/unifi-core/app/hooks/pre-start)
outlasts systemd's start timeout on loaded hosts, and a hook killed for that
leaves nothing behind to say which command it was stuck in. This runs the hook
unchanged with bash's xtrace stamped by $EPOCHREALTIME (no fork per line), and
writes a report: the total, the slowest steps, and, if systemd sends SIGTERM
first, the step that was still running.

The report goes to a file, not the journal: the unit's LogLevelMax=warning
drops anything this writes there, and journald is unreliable in this image.
"""

import signal
import subprocess
import sys
import time

REPORT = "/var/log/unifi-core-pre-start.log"
SLOWEST = 8
#: bash 5 for $EPOCHREALTIME, as the image ships. Older shells still run the
#: hook; the report just has no steps.
BASH = "/bin/bash"
#: Set inside the shell: bash ignores PS4 from the environment when run as
#: root, which is how systemd runs this hook (forge run 485 traced nothing).
TRACE = 'PS4="+\\${EPOCHREALTIME} "; set -x; . "$0"'


def parse(line):
    """(timestamp, command) for an xtrace line, or None for anything else."""
    if not line.startswith("+"):
        return None
    stamp, _, command = line.lstrip("+").partition(" ")
    try:
        return float(stamp), command.rstrip("\n")
    except ValueError:
        return None


def durations(steps, end):
    """[(seconds, command)] for each traced step: the gap to the next one."""
    out = []
    for i, (stamp, command) in enumerate(steps):
        until = steps[i + 1][0] if i + 1 < len(steps) else end
        out.append((until - stamp, command))
    return out


def report(hook, steps, started, end, outcome):
    lines = [f"{hook}: {outcome} after {end - started:.1f}s, {len(steps)} traced steps"]
    if steps and outcome.startswith("killed"):
        stamp, command = steps[-1]
        lines.append(f"  still running for {end - stamp:.1f}s: {command}")
    for seconds, command in sorted(durations(steps, end), reverse=True)[:SLOWEST]:
        lines.append(f"  {seconds:7.2f}s  {command[:200]}")
    return "\n".join(lines) + "\n"


def write(text, path=None):
    try:
        with open(path or REPORT, "a") as handle:
            handle.write(f"--- {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n{text}")
    except OSError:
        pass


def main(argv=None):
    hook = (argv or sys.argv[1:])[0]
    started = time.time()
    proc = subprocess.Popen(
        [BASH, "-c", TRACE, hook], stderr=subprocess.PIPE, text=True, errors="replace"
    )
    steps = []  # type: list

    def killed(signum, frame):
        # systemd's start timeout: say where the hook was before it goes.
        write(report(hook, steps, started, time.time(), f"killed by signal {signum}"))
        proc.terminate()
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, killed)
    for line in proc.stderr or ():
        step = parse(line)
        if step is None:
            sys.stderr.write(line)
        else:
            steps.append(step)
    code = proc.wait()
    write(report(hook, steps, started, time.time(), f"exited {code}"))
    return code


if __name__ == "__main__":
    sys.exit(main())
