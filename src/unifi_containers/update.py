"""Cron driver: run one updater lane and open its bump PR.

Most lanes' PRs merge themselves once checks pass. The network11 lane's do
not: a new Network version is a decision, so its PR waits for a person.

Every endpoint comes from the CI_* variables; the credential is UNIFI_BOT_TOKEN.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

from unifi_containers import forge, gitops, pins_manifest
from unifi_containers.updaters import network as network_updater
from unifi_containers.updaters import uos as uos_updater

AUTOMATED_BODY = "Automated update ({lane} lane)."


@dataclass(frozen=True)
class Lane:
    bump: Callable[[], Optional[str]]
    prefix: str  # commit-subject and branch prefix
    files: tuple[str, ...]
    base: str  # branch the PR targets
    automerge: bool = True
    title: str = "bump to {version}"
    body: Optional[Callable[[str], str]] = None  # version -> PR body


LANES = {
    "stable": Lane(
        lambda: network_updater.bump(write=True),
        "network",
        ("network/Dockerfile", "README.md"),
        "main",
    ),
    "network10": Lane(
        lambda: uos_updater.bump(write=True),
        "uos-network10",
        (uos_updater.PINS, "README.md"),
        "main",
    ),
    "network11": Lane(
        lambda: uos_updater.bump_network11_app(write=True),
        "uos-network11",
        (uos_updater.NETWORK11_PINS,),
        "main",
        automerge=False,
        title="bump Network to {version}",
        body=uos_updater.network11_pr_body,
    ),
    # The released image digests consumers read.
    "pins": Lane(
        pins_manifest.bump,
        "pins",
        ("pins.json",),
        "main",
        title="refresh pins.json ({version})",
    ),
}


@dataclass(frozen=True)
class Bump:
    lane: str
    version: str  # 10.4.57 — what the tag will carry
    prefix: str
    files: tuple[str, ...]
    base: str
    branch: str
    title: str = ""
    automerge: bool = True


def plan(lane_name, version):
    """The bump to make, or None when the updater found nothing newer."""
    lane = LANES.get(lane_name)
    if lane is None:
        raise ValueError(f"unknown lane: {lane_name}")
    if version is None:
        return None
    return Bump(
        lane=lane_name,
        version=version,
        prefix=lane.prefix,
        files=lane.files,
        base=lane.base,
        branch=f"bump/{lane.prefix}-{version}",
        title=f"{lane.prefix}: {lane.title.format(version=version)}",
        automerge=lane.automerge,
    )


def open_pull(client, bump, body):
    """Open the bump PR, or find the one an earlier run left behind."""
    number = client.create_pull(bump.base, bump.branch, bump.title, body)
    if number is None:
        number = client.find_pull(bump.branch)
    if number is None:
        raise forge.ForgeError("failed to create or find the bump PR")
    return number


#: How long a bump PR may stay open before the lane calls it stalled.
#:
#: The lane cannot tell "up to date" from "wedged" by looking at its own run
#: outcomes — both are green — and twice in two days a broken credential froze
#: the bump machinery while every check reported healthy. This is the assertion
#: that distinguishes them: once a bump is due, it must actually land. A day is
#: long enough that the normal path (open, check, automerge, all within
#: minutes) never trips it, and short enough that a freeze surfaces on the next
#: nightly run rather than whenever somebody happens to read the PR list.
STALE_AFTER_HOURS = 24


def hours_open(opened_at, now=None):
    """How long a PR has been open, in hours. None when the forge did not say."""
    if opened_at is None:
        return None
    if isinstance(opened_at, str):
        opened_at = datetime.fromisoformat(opened_at.replace("Z", "+00:00"))
    if opened_at.tzinfo is None:
        opened_at = opened_at.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (now - opened_at).total_seconds() / 3600


def check_not_stalled(client, bump, limit=STALE_AFTER_HOURS, now=None):
    """Fail the lane when this bump has been waiting too long to land.

    Raises only on a PR that is genuinely old. An unknown open time is not
    treated as stale: a missing field must not invent a failure.
    """
    age = hours_open(client.pull_opened_at(bump.branch), now=now)
    if age is None or age < limit:
        return
    raise forge.ForgeError(
        f"{bump.lane} has been waiting {age:.0f}h to move to {bump.version}: "
        f"the bump PR from {bump.branch} is open but not landing, so the lane "
        f"is stalled rather than up to date"
    )


def run_lane(lane):
    """Run one updater lane and open its bump PR."""
    gitops.trust_workdir()
    repo = gitops.repository()
    target = gitops.push_target()

    # Start from this lane's base, not from wherever the previous lane finished.
    # The lanes are consecutive steps in one workspace, so without this the
    # network10 bump is computed against — and committed on top of — the
    # stable lane's bump, and its PR auto-merges that to main.
    gitops.reset_to_remote_branch(target.url, LANES[lane].base, token=target.token, repo=repo)

    version = LANES[lane].bump()
    print(f"{lane}: {version or 'up to date'}")

    bump = plan(lane, version)
    if bump is None:
        return 0

    client = forge.Forge.from_env()

    theirs = gitops.others_commits(
        target.url, bump.branch, gitops.IDENTITY, token=target.token, repo=repo
    )
    if theirs:
        raise gitops.GitError(
            f"refusing to overwrite {bump.branch}, which has commits this updater did not make: "
            f"{', '.join(theirs)}. Merge or delete the branch."
        )

    gitops.checkout_new_branch(repo, bump.branch)
    gitops.commit(repo, bump.files, bump.title, gitops.signature(*gitops.IDENTITY))

    gitops.push(
        target.url,
        f"refs/heads/{bump.branch}:refs/heads/{bump.branch}",
        token=target.token,
        force=True,
        repo=repo,
    )

    make_body = LANES[lane].body
    body = make_body(bump.version) if make_body else AUTOMATED_BODY.format(lane=bump.lane)
    number = open_pull(client, bump, body)
    if not bump.automerge:
        # Waiting on a person is this PR's normal state, not a stall.
        print(f"opened PR #{number} for review ({bump.lane} {bump.version})")
        return 0
    client.merge_when_green(number)
    print(f"opened auto-merging PR #{number} ({bump.lane} {bump.version})")

    # Last, so the auto-merge is scheduled either way: a stalled lane should
    # still take every chance to unstick itself while it reports the stall.
    check_not_stalled(client, bump)
    return 0
