"""pins.json is generated: hold the generator and the committed file to the release model."""

import json
from pathlib import Path

import pytest

from unifi_containers import pins_manifest, release

ROOT = Path(__file__).resolve().parents[2]
TAGS = [
    "network/10.6.109-5",
    "network/10.6.111-1",
    "uos-network10/6.0.24-2",
    "uos-network11/6.0.21-1",
    "uos-network11/6.0.24-2",
    "testkit/v0.1.0",
]
APPS = {"uos-network10/6.0.24-2": "10.6.109-1-1", "uos-network11/6.0.24-2": "11.1.61-38169-1"}


def file_at(tag, path):
    return f"UOS_APP_VERSION={APPS[tag]}\n"


def resolver(versions):
    def resolve(ref):
        build = versions["uos-network" if "os-server" in ref else "network"]
        return "sha256:" + "a" * 64, {"org.opencontainers.image.version": build}

    return resolve


def test_manifest_records_the_newest_release_of_each_product():
    content = pins_manifest.manifest(
        TAGS, file_at, resolver({"network": "10.6.111-1", "uos-network": "6.0.24-2"})
    )
    images = json.loads(content)["images"]
    assert images["network"]["release"] == "network/10.6.111-1"
    assert images["network"]["variants"]["sim"] == (
        "ghcr.io/oddparts/unifi-network:10.6.111-sim@sha256:" + "a" * 64
    )
    assert images["uos-network11"]["network_version"] == "11.1.61"
    assert images["uos-network11"]["variants"]["migrated_zbf"].startswith(
        "ghcr.io/oddparts/unifi-os-server:11.1.61-uos6.0.24-migrated-zbf@"
    )


def test_a_tag_still_holding_the_previous_build_is_refused():
    with pytest.raises(ValueError, match="not network/10.6.111-1"):
        pins_manifest.manifest(
            TAGS, file_at, resolver({"network": "10.6.109-5", "uos-network": "6.0.24-2"})
        )


def test_committed_pins_json_covers_every_variant_by_digest():
    images = json.loads((ROOT / "pins.json").read_text())["images"]
    assert sorted(images) == sorted(release.IMAGES)
    for product, entry in images.items():
        rel = release.parse(entry["release"])
        assert rel.product == product
        network = None if product == "network" else entry["network_version"]
        tags = release.version_tags(rel, network)
        assert sorted(entry["variants"]) == sorted(tags)
        for variant, ref in entry["variants"].items():
            name, digest = ref.split("@")
            assert name == f"{rel.image}:{tags[variant]}"
            assert digest.startswith("sha256:") and len(digest) == 71
