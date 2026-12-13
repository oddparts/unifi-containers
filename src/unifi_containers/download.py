"""The HTTP the CI lanes do: fetches, streamed downloads, checksums.

Ubiquiti's CDNs are picky about default client agents, and dl.ui.com answers a
302 to its CDN that httpx does not follow unless told to — so every call here
carries the same headers and `follow_redirects`.
"""

import hashlib
import io

import httpx

CHUNK = 1 << 20
HEADERS = {"User-Agent": "Mozilla/5.0 (unifi-containers updater)"}


class ChecksumError(RuntimeError):
    """A downloaded artifact is not the one that was pinned."""


def fetch(url):
    """The whole body of `url`. Raises httpx's own errors on failure."""
    response = httpx.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
    response.raise_for_status()
    return response.content


class Ranged(io.RawIOBase):
    """A seekable, read-only view of `url` that fetches only the bytes asked for.

    Reading one small member out of a 750 MB installer, or a .deb's control
    file out of its head, costs a few range requests instead of the download.
    """

    def __init__(self, url, client=None):
        self.url = url
        self.client = client or httpx.Client(headers=HEADERS, timeout=60, follow_redirects=True)
        probe = self.client.get(url, headers={"Range": "bytes=0-0"})
        probe.raise_for_status()
        if probe.status_code != 206:
            raise RuntimeError(f"{url} does not serve byte ranges (HTTP {probe.status_code})")
        self.size = int(probe.headers["Content-Range"].rsplit("/", 1)[1])
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = base + offset
        return self.pos

    def readinto(self, buffer):
        if self.pos >= self.size or not len(buffer):
            return 0
        end = min(self.pos + len(buffer), self.size) - 1
        response = self.client.get(self.url, headers={"Range": f"bytes={self.pos}-{end}"})
        response.raise_for_status()
        data = response.content
        buffer[: len(data)] = data
        self.pos += len(data)
        return len(data)


def open_ranged(url):
    """`url` as a buffered, seekable file that reads over HTTP ranges."""
    return io.BufferedReader(Ranged(url), 1 << 16)


def url_exists(url):
    """Whether a HEAD of `url` answers 200. A transport failure counts as "no"."""
    try:
        response = httpx.head(url, headers=HEADERS, timeout=30, follow_redirects=True)
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def download(url, dest):
    """Stream `url` to `dest`, never holding the payload in memory."""
    with httpx.stream("GET", url, headers=HEADERS, timeout=300, follow_redirects=True) as response:
        response.raise_for_status()
        with open(str(dest), "wb") as out:
            for block in response.iter_bytes(CHUNK):
                out.write(block)
    return dest


def sha256_of_url(url):
    """Checksum `url` as it streams, never landing it on disk."""
    digest = hashlib.sha256()
    with httpx.stream("GET", url, headers=HEADERS, timeout=300, follow_redirects=True) as response:
        response.raise_for_status()
        for block in response.iter_bytes(CHUNK):
            digest.update(block)
    return digest.hexdigest()


def sha256_of(path):
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(path, expected):
    """Fail loudly on a checksum mismatch, naming both digests."""
    actual = sha256_of(path)
    if actual != expected.lower():
        raise ChecksumError(f"sha256 mismatch for {path}: expected {expected}, got {actual}")
    return actual
