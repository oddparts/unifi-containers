"""One variable moves the image refs to a mirror, the way testkit's Mirror does."""

import pytest

from unifi_containers import testing


@pytest.mark.parametrize(
    "ref,want",
    [
        ("ghcr.io/oddparts/unifi-emu:1@sha256:ab", "m.example/u/oddparts/unifi-emu:1@sha256:ab"),
        ("localhost/x:1", "m.example/u/x:1"),
        ("registry:5000/x", "m.example/u/x"),
        ("unifi-network:ci", "unifi-network:ci"),
        ("library/ubuntu", "library/ubuntu"),
    ],
)
def test_a_ref_that_names_a_registry_moves_to_the_mirror(monkeypatch, ref, want):
    monkeypatch.setenv(testing.MIRROR_ENV, "m.example/u/")
    assert testing.mirrored(ref) == want


def test_image_pins_follow_the_mirror(monkeypatch):
    monkeypatch.setenv(testing.MIRROR_ENV, "m.example")
    assert testing._pin("UNIFI_TEST_UNSET", "ghcr.io/o/i:1") == "m.example/o/i:1"
    assert testing._pin("UNIFI_TEST_UNSET", None) is None


def test_without_a_mirror_refs_are_left_alone(monkeypatch):
    monkeypatch.delenv(testing.MIRROR_ENV, raising=False)
    assert testing.mirrored("ghcr.io/o/i:1") == "ghcr.io/o/i:1"
