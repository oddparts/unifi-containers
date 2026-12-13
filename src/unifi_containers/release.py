"""The release model: one regex, one place, one answer.

A git tag names a release completely — `network/10.4.57-1`,
`uos-network10/6.0.24-3`. Product prefixes are exact and a revision is always
present.

`network` is the standalone Network application. The two UniFi OS products are
named for the Network family they test, because that is what a consumer picks
between: `uos-network10` ships UniFi OS with the Network its installer bundles,
and `uos-network11` ships UniFi OS 6 with a Network 11 chosen by hand. Both
publish into one package, so each version tag carries both versions, and each
product slides its own names: neither can move the other's.
"""

import re
from dataclasses import dataclass

from packaging.version import Version

IMAGES = {
    "network": "ghcr.io/oddparts/unifi-network",
    "uos-network10": "ghcr.io/oddparts/unifi-os-server",
    "uos-network11": "ghcr.io/oddparts/unifi-os-server",
}

_STANDARD_VARIANTS = {"base": "", "sim": "-sim", "seeded": "-seeded"}

#: Every variant a product publishes, and the suffix its version tag carries.
#: Network 11 has no simulation mode, so its lane has no -sim. Its upgrade
#: variant ships Network 10.x with 11.x staged, for the database migration only
#: an upgrade performs; the migrated variants ship a fixture site that has
#: already been through it, with the legacy firewall or zone-based beforehand.
#: Variant names are shell-safe: workflows build variables from them.
VARIANTS = {
    "network": _STANDARD_VARIANTS,
    "uos-network10": _STANDARD_VARIANTS,
    "uos-network11": {
        "base": "",
        "seeded": "-seeded",
        "upgrade": "-upgrade",
        "migrated": "-migrated",
        "migrated_zbf": "-migrated-zbf",
    },
}

#: The unqualified floating names a product's highest release carries, and the
#: variant each one tracks. The UniFi OS lanes share a package, so their names
#: say which Network they carry; `latest` belongs to the standalone image.
GLOBALS = {
    "network": {"latest": "base", "sim": "sim", "seeded": "seeded"},
    "uos-network10": {
        "network10": "base",
        "network10-sim": "sim",
        "network10-seeded": "seeded",
    },
    "uos-network11": {
        "network11": "base",
        "network11-seeded": "seeded",
        "network11-upgrade": "upgrade",
        "network11-migrated": "migrated",
        "network11-migrated-zbf": "migrated_zbf",
    },
}

#: Anchored and exhaustive. A tag that does not match is not a release, and
#: callers are expected to say so rather than guess. Retired `-rc` tags and the
#: old `unifi-os/` and `unifi-os-rc/` tags no longer match, which is what keeps
#: them out of every build-number decision.
TAG_RE = re.compile(
    r"^(?P<product>network|uos-network10|uos-network11)/"
    r"(?P<upstream>\d+\.\d+\.\d+)-(?P<revision>\d+)$"
)


@dataclass(frozen=True)
class Release:
    product: str
    upstream: str  # 10.4.57
    revision: int  # 1

    @property
    def image(self):
        return IMAGES[self.product]

    @property
    def version(self):
        """The published image tag: what a consumer pins."""
        return f"{self.upstream}-{self.revision}"

    @property
    def git_tag(self):
        return f"{self.product}/{self.version}"


def parse(git_tag):
    """A Release from a git tag, or None if the tag is not a release."""
    match = TAG_RE.match(git_tag)
    if not match:
        return None
    return Release(
        product=match.group("product"),
        upstream=match.group("upstream"),
        revision=int(match.group("revision")),
    )


def releases_for(tags, product):
    """Every release of `product` in `tags`; anything that is not a release tag does not match."""
    parsed = (parse(tag) for tag in tags)
    return [r for r in parsed if r is not None and r.product == product]


def builds_of(tags, product, upstream):
    """Every build of one upstream version."""
    return [r for r in releases_for(tags, product) if r.upstream == upstream]


def highest(tags, product):
    """The greatest release of `product`, or None.

    `version` is valid PEP 440 as it stands — `10.4.57-1` is post-release 1 of
    10.4.57 — so `packaging` orders builds and versions for us.
    """
    pool = releases_for(tags, product)
    return max(pool, key=lambda r: Version(r.version)) if pool else None


def next_release(tags, product, upstream):
    """The next release to cut for `upstream`: revision 1, or one past its highest revision."""
    same = builds_of(tags, product, upstream)
    revision = max((r.revision for r in same), default=0) + 1
    return Release(product=product, upstream=upstream, revision=revision)


def is_highest_stable(tags, release):
    """True when `release` tops its product's releases, so it carries the global names."""
    top = highest(tags + [release.git_tag], release.product)
    return top is not None and Version(top.version) == Version(release.version)


def is_highest_build(tags, release):
    """True when no later build of this upstream version exists.

    Every published tag slides, so this is what stops re-running an older
    build's release workflow from pointing a tag back at the older image.
    """
    same = builds_of(tags, release.product, release.upstream)
    return all(r.revision <= release.revision for r in same)


def version_prefix(release, network=None):
    """What every version tag of `release` starts with.

    The standalone image's version is the Network version. A UniFi OS tag's
    is the UniFi OS version, which alone does not say which Network the image
    runs, so `network` (the pinned app's X.Y.Z) leads.
    """
    if release.product == "network":
        return release.upstream
    if not network:
        raise ValueError(f"{release.git_tag} needs the pinned Network version to name its images")
    return f"{network}-uos{release.upstream}"


def version_tags(release, network=None):
    """The version-level names this release's variants are pushed to, one per variant.

    Build numbers are a git concept and never appear here.
    """
    prefix = version_prefix(release, network)
    return {variant: f"{prefix}{suffix}" for variant, suffix in VARIANTS[release.product].items()}


def global_tags(release, is_top):
    """The unqualified floating names, which follow the product's highest release."""
    return list(GLOBALS[release.product]) if is_top else []


def sliding_tags(release, is_newest_build, is_top, network=None):
    """Every GHCR name that ends up pointing at this release. For reporting.

    Empty for anything but the newest build: see `is_highest_build`.
    """
    if not is_newest_build:
        return []
    return list(version_tags(release, network).values()) + global_tags(release, is_top)
