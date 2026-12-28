"""pins.json: every released image ref with its digest, for consumers to read.

The versions and build numbers come from the release tags and the pins each tag
was cut from. The digests exist only in the registry, because the release
workflows build on the GitHub mirror, so they are read back from there.
"""

import hashlib
import json
from pathlib import Path

import httpx
from packaging.version import Version

from unifi_containers import gitops, pins, release

PATH = Path("pins.json")

_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
_MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)


def resolve(ref, client):
    """(digest, OCI labels) of a ghcr.io tag, read anonymously."""
    repo, tag = ref.removeprefix("ghcr.io/").split(":")
    token = client.get(f"https://ghcr.io/token?scope=repository:{repo}:pull")
    headers = {
        "Authorization": f"Bearer {token.raise_for_status().json()['token']}",
        "Accept": ", ".join(_INDEX_TYPES + _MANIFEST_TYPES),
    }

    def get(path):
        url = f"https://ghcr.io/v2/{repo}/{path}"
        return client.get(url, headers=headers, follow_redirects=True).raise_for_status()

    top = get(f"manifests/{tag}")
    manifest = top.json()
    if "manifests" in manifest:
        # Both architectures are built from one commit; amd64 speaks for the list.
        child = next(
            m for m in manifest["manifests"] if m.get("platform", {}).get("architecture") == "amd64"
        )
        manifest = get(f"manifests/{child['digest']}").json()
    config = get(f"blobs/{manifest['config']['digest']}").json()
    return top.headers["docker-content-digest"], config["config"]["Labels"]


def manifest(tags, file_at, resolve_ref):
    """The pins.json content for each product's newest release.

    `file_at(git_tag, path)` reads a pins file as that release was cut from it.
    Refuses an image tag that does not yet hold that release, so a failed or
    unfinished release is never recorded as the previous image.
    """
    images = {}
    for product in sorted(release.IMAGES):
        pool = release.releases_for(tags, product)
        if not pool:
            raise ValueError(f"{product} has no release tag")
        rel = max(pool, key=lambda r: Version(r.version))
        network = None
        if product != "network":
            env = pins.env_values(file_at(rel.git_tag, pins.pin_file(product)))
            network = env.get(pins.UOS_APP_KEY, "").split("-")[0]
        variants = {}
        for variant, tag in release.version_tags(rel, network).items():
            ref = f"{rel.image}:{tag}"
            digest, labels = resolve_ref(ref)
            built = labels.get("org.opencontainers.image.version")
            if built != rel.version:
                raise ValueError(f"{ref} holds build {built}, not {rel.git_tag}")
            variants[variant] = f"{ref}@{digest}"
        images[product] = {
            "release": rel.git_tag,
            "network_version": network or rel.upstream,
            "variants": variants,
        }
    return json.dumps({"schema": 1, "images": images}, indent=2) + "\n"


def bump():
    """Rewrite pins.json. Returns an id for the new content, or None if unchanged."""
    gitops.trust_workdir()
    repo = gitops.repository()
    target = gitops.push_target()
    # CI checkouts carry no tags; a local clone uses the ones it has.
    if target.token:
        gitops.fetch_tags(target.url, token=target.token, repo=repo)
    with httpx.Client(timeout=30) as client:
        content = manifest(
            gitops.tags(repo),
            lambda tag, path: gitops.file_at(repo, f"refs/tags/{tag}", path),
            lambda ref: resolve(ref, client),
        )
    if PATH.exists() and PATH.read_text() == content:
        return None
    PATH.write_text(content)
    return hashlib.sha256(content.encode()).hexdigest()[:12]
