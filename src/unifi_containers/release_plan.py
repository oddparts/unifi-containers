"""Turn a release git tag into everything a release workflow needs.

So no workflow ever parses a version string. The pin check rides along and
exits 1 on disagreement, so a mis-typed tag fails at the workflow's first step.
"""

import sys
from dataclasses import dataclass
from typing import Optional

from unifi_containers import gitops, pins, release


@dataclass(frozen=True)
class Plan:
    release: release.Release
    pinned: str
    #: The X.Y.Z of the Network app a UniFi OS product pins, which leads its
    #: image tags. None for the standalone network product.
    network: Optional[str]
    #: The newest build of this upstream version on this channel.
    newest_build: bool
    #: The highest release of this product, which carries its floating names.
    top: bool


def plan(git_tag, tags, pinned_lookup=pins.pinned_version, app_lookup=pins.pinned_app_version):
    """A Plan for a release tag, or raise ValueError."""
    rel = release.parse(git_tag)
    if rel is None:
        raise ValueError(
            f"{git_tag!r} is not a release tag. Expected "
            f"<product>/<version>-<revision>, e.g. network/10.4.57-1 or "
            f"uos-network10/6.0.24-3"
        )

    pinned = pinned_lookup(rel.product)
    if pinned != rel.upstream:
        raise ValueError(
            f"{git_tag} names upstream {rel.upstream} but {rel.product} pins "
            f"{pinned}. Tag and pin must agree or the release publishes an "
            f"image built from a different upstream version than its tag says."
        )

    network = app_lookup(rel.product)
    refused = pins.wrong_major(rel.product, network)
    if refused:
        raise ValueError(f"{git_tag}: {refused}")
    # Raises before anything is built when a UniFi OS pin has no app version,
    # rather than after, when the push targets turn out to be unnameable.
    release.version_prefix(rel, network)

    return Plan(
        release=rel,
        pinned=pinned,
        network=network,
        newest_build=release.is_highest_build(tags, rel),
        top=release.is_highest_stable(tags, rel),
    )


def emit(plan, stream):
    """Write the GITHUB_OUTPUT lines the release workflows read.

    Push and slide targets are separate: a variant is *pushed* to its
    version-level tag, and the unqualified names are pointed at that digest after.
    """
    rel = plan.release
    version = release.version_tags(rel, plan.network) if plan.newest_build else {}
    variants = release.VARIANTS[rel.product]
    values = [
        ("publish", "true" if plan.newest_build else "false"),
        ("image", rel.image),
        # Which variants this product builds, so a workflow loops instead of
        # hard-coding a list one product does not have.
        ("variants", " ".join(variants) if plan.newest_build else ""),
        *[(f"push_{variant}", version.get(variant, "")) for variant in variants],
        ("globals", " ".join(release.global_tags(rel, plan.top)) if plan.newest_build else ""),
        # Reporting only. Never a push target -- it carries the build number.
        ("build", rel.version),
    ]
    for key, value in values:
        print(f"{key}={value}", file=stream)


def report(tag, github=False):
    """Describe a release, or emit its GITHUB_OUTPUT lines."""
    try:
        gitops.trust_workdir()
        if github:
            # actions/checkout replaces the annotated tag with a plain one.
            gitops.fetch_tags(gitops.push_target().url)
            gitops.verify_cut(gitops.repository(), tag)
        result = plan(tag, gitops.tags())
    except (ValueError, gitops.GitError) as exc:
        # Never fall back to "no tags": that reads as "this is the newest build"
        # and would slide `latest` onto a superseded image.
        print(f"release-plan: {exc}", file=sys.stderr)
        return 1

    if github:
        emit(result, sys.stdout)
        return 0

    rel = result.release
    print(f"{rel.product}: {rel.upstream}, build {rel.revision}")
    print(f"  image        {rel.image}")
    print(f"  pinned       {result.pinned}")
    if result.network:
        print(f"  network      {result.network}")
    print(f"  newest build {result.newest_build}")
    print(f"  highest      {result.top}")
    sliding = release.sliding_tags(rel, result.newest_build, result.top, result.network)
    print(f"  tags         {' '.join(sliding) or '(none)'}")
    return 0
