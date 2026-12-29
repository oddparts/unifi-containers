"""Lane -> decision. The Forgejo calls are deliberately not tested.

What can regress here is the mapping: which updater a lane runs, which files
its bump stages, which branch the PR targets, and whether "nothing changed"
is recognised. A wrong base branch merges an RC into main.
"""

from datetime import datetime, timezone

import pygit2
import pytest

from unifi_containers import gitops, update


def test_stable_lane_targets_main_with_the_network_files():
    bump = update.plan("stable", "10.4.57")
    assert bump.version == "10.4.57"
    assert bump.prefix == "network"
    assert bump.base == "main"
    assert bump.branch == "bump/network-10.4.57"
    assert bump.files == ("network/Dockerfile", "README.md")


def test_network10_lane_stages_pins_not_the_dockerfile():
    bump = update.plan("network10", "6.0.30")
    assert bump.prefix == "uos-network10"
    assert bump.base == "main"
    assert bump.files == ("unifi-os/pins-network10.env", "README.md")
    assert bump.branch == "bump/uos-network10-6.0.30"


@pytest.mark.parametrize("lane", ["stable", "network10", "network11"])
def test_no_newer_version_short_circuits_every_lane(lane):
    # The updaters return None rather than printing a sentence for the caller to
    # recognise, so there is no phrasing to keep in step.
    assert update.plan(lane, None) is None


def test_an_unknown_lane_is_refused():
    with pytest.raises(ValueError):
        update.plan("nightly", "10.4.57")


class FakeForge:
    def __init__(self, rc_dockerfile=None):
        self.rc_dockerfile = rc_dockerfile
        self.calls = []

    def raw_file(self, ref, path):
        self.calls.append(("raw_file", ref, path))
        return self.rc_dockerfile

    def delete_branch(self, name):
        self.calls.append(("delete_branch", name))
        return True

    def create_branch(self, name, from_ref):
        self.calls.append(("create_branch", name, from_ref))


# --- the stalled-lane assertion ---------------------------------------
#
# A lane that cannot land its bump reports green on every run outcome, which
# is how a broken credential froze this machinery for two days unnoticed.


class _Client:
    def __init__(self, opened_at):
        self._opened_at = opened_at

    def pull_opened_at(self, head):
        return self._opened_at


BUMP = update.Bump(
    lane="network10",
    version="6.0.30",
    prefix="uos-network10",
    files=(),
    base="main",
    branch="bump/uos-network10-6.0.30",
)

NOW = datetime(2026, 9, 13, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "opened,expected",
    [
        ("2026-09-13T11:00:00Z", 1.0),
        ("2026-09-11T12:00:00Z", 48.0),
        (datetime(2026, 9, 13, 6, 0, tzinfo=timezone.utc), 6.0),
        # A forge that answers without a timezone still means UTC.
        (datetime(2026, 9, 13, 6, 0), 6.0),
    ],
)
def test_hours_open_reads_every_shape_the_forge_returns(opened, expected):
    assert update.hours_open(opened, now=NOW) == pytest.approx(expected)


def test_a_fresh_bump_pr_is_not_a_stall():
    # The normal path opens, checks and merges within minutes.
    update.check_not_stalled(_Client(NOW.isoformat()), BUMP, now=NOW)


def test_a_bump_that_has_not_landed_in_a_day_fails_the_lane():
    with pytest.raises(update.forge.ForgeError, match="stalled rather than up to date"):
        update.check_not_stalled(_Client("2026-09-11T12:00:00Z"), BUMP, now=NOW)


def test_the_error_names_the_lane_and_the_version_it_is_stuck_below():
    with pytest.raises(update.forge.ForgeError) as excinfo:
        update.check_not_stalled(_Client("2026-09-11T12:00:00Z"), BUMP, now=NOW)
    assert "network10" in str(excinfo.value) and "6.0.30" in str(excinfo.value)


def test_an_unknown_open_time_is_not_a_stall():
    # A missing field must not invent a failure; only a measured age can.
    update.check_not_stalled(_Client(None), BUMP, now=NOW)


def test_network11_lane_proposes_network_without_merging():
    bump = update.plan("network11", "11.2.3-39000-1")
    assert bump.files == ("unifi-os/pins-network11.env",)
    assert bump.base == "main"
    assert bump.branch == "bump/uos-network11-11.2.3-39000-1"
    assert bump.title == "uos-network11: bump Network to 11.2.3-39000-1"
    assert bump.automerge is False


def test_the_automerging_lanes_keep_their_titles():
    assert update.plan("network10", "6.0.30").title == "uos-network10: bump to 6.0.30"
    assert update.plan("stable", "10.6.120").title == "network: bump to 10.6.120"
    assert update.plan("network10", "6.0.30").automerge


def test_the_old_lane_names_are_gone():
    for lane in ("uos", "rc"):
        with pytest.raises(ValueError):
            update.plan(lane, "6.0.30")


# --- a person's commits on a bump branch ------------------------------


def origin_with_a_bump_branch(tmp_path, author=None, committer=None):
    """A bare remote with main, and a bump branch one commit ahead of it."""
    bare = tmp_path / "origin.git"
    pygit2.init_repository(str(bare), bare=True, initial_head="main")
    work = pygit2.init_repository(str(tmp_path / "work"), initial_head="main")
    bot = pygit2.Signature(*gitops.IDENTITY)
    (tmp_path / "work" / "pins").write_text("1")
    work.index.add("pins")
    tree = work.index.write_tree()
    base = work.create_commit("refs/heads/main", bot, bot, "base", tree, [])
    work.create_commit(
        "refs/heads/bump/network-2", author or bot, committer or bot, "bump", tree, [base]
    )
    remote = work.remotes.create("origin", str(bare))
    remote.push(["refs/heads/main:refs/heads/main"])
    remote.push(["refs/heads/bump/network-2:refs/heads/bump/network-2"])
    return str(bare), work


def run_the_lane(tmp_path, monkeypatch, url):
    """run_lane against a real clone of `url`, proposing version 2."""
    clone = pygit2.clone_repository(url, str(tmp_path / "clone"))
    path = tmp_path / "clone" / "pins"

    def bump():
        path.write_text("2")
        return "2"

    monkeypatch.setitem(update.LANES, "stable", update.Lane(bump, "network", ("pins",), "main"))
    monkeypatch.setattr(gitops, "repository", lambda: clone)
    monkeypatch.setattr(gitops, "push_target", lambda: gitops.PushTarget(url, None))
    monkeypatch.setattr(update, "open_pull", lambda client, bump, body: 1)

    class Client:
        def merge_when_green(self, number):
            pass

        def pull_opened_at(self, head):
            return None

    monkeypatch.setattr(update.forge.Forge, "from_env", classmethod(lambda cls: Client()))
    return update.run_lane("stable")


def tip(url):
    return pygit2.Repository(url).references["refs/heads/bump/network-2"].peel(pygit2.Commit)


@pytest.mark.parametrize("role", ["author", "committer"])
def test_a_persons_commit_on_the_bump_branch_is_not_overwritten(tmp_path, monkeypatch, role):
    person = pygit2.Signature("A Person", "person@example.com")
    url, _ = origin_with_a_bump_branch(tmp_path, **{role: person})
    theirs = tip(url).id
    with pytest.raises(gitops.GitError, match="refusing to overwrite"):
        run_the_lane(tmp_path, monkeypatch, url)
    assert tip(url).id == theirs


def test_the_updaters_own_bump_branch_is_replaced(tmp_path, monkeypatch):
    url, _ = origin_with_a_bump_branch(tmp_path)
    before = tip(url).id
    assert run_the_lane(tmp_path, monkeypatch, url) == 0
    assert tip(url).id != before
