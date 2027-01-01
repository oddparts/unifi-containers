"""Tests for unifi_containers.make_seed.snapshot on docker-py, without a daemon."""

import pytest
from docker.errors import DockerException, ImageNotFound

from unifi_containers import docker, make_seed


class _FakeContainer:
    def __init__(self, chunks=(), status=0, stderr=b"", fail_wait=None):
        self.chunks = chunks
        self.status = status
        self.stderr = stderr
        self.fail_wait = fail_wait
        self.events = []

    def attach(self, **kwargs):
        self.events.append(("attach", kwargs))
        chunks = self.chunks

        class _Stream:
            def __init__(self):
                self._it = iter(chunks)

            def __iter__(self):
                return self

            def __next__(self):
                return next(self._it)

            def close(self):
                pass

        return _Stream()

    def start(self):
        self.events.append(("start",))

    def wait(self):
        self.events.append(("wait",))
        if self.fail_wait is not None:
            raise self.fail_wait
        return {"StatusCode": self.status}

    def logs(self, **kwargs):
        self.events.append(("logs", kwargs))
        return self.stderr

    def remove(self, force=False):
        self.events.append(("remove", force))


class _FakeClient:
    def __init__(self, container, pull_first=False):
        self.container = container
        self.pull_first = pull_first
        self.pulled = []
        self.created = []
        self.containers = self
        self.images = self

    def create(self, image, command=None, volumes=None):
        self.created.append((image, command, volumes))
        if self.pull_first and not self.pulled:
            raise ImageNotFound("missing")
        return self.container

    def pull(self, image):
        self.pulled.append(image)


def test_snapshot_streams_tar_atomically_and_cleans_up(tmp_path):
    container = _FakeContainer(chunks=[b"chunk1", b"chunk2"])
    client = _FakeClient(container)
    out = tmp_path / "seed.tgz"

    make_seed.snapshot("seedvol", out, exclude=("*.tmp",), client=client)

    assert out.read_bytes() == b"chunk1chunk2"
    assert not (tmp_path / "seed.tgz.partial").exists()
    assert client.created == [
        (
            "alpine",
            ["tar", "-czf", "-", "-C", "/unifi", "--exclude", "*.tmp", "."],
            {"seedvol": {"bind": "/unifi", "mode": "ro"}},
        )
    ]
    assert ("remove", True) in container.events


def test_snapshot_pulls_alpine_when_missing(tmp_path):
    container = _FakeContainer(chunks=[b"ok"])
    client = _FakeClient(container, pull_first=True)
    out = tmp_path / "seed.tgz"

    make_seed.snapshot("seedvol", out, client=client)

    assert client.pulled == ["alpine"]
    assert len(client.created) == 2
    assert out.read_bytes() == b"ok"


def test_snapshot_cleans_partial_and_raises_on_nonzero_exit(tmp_path):
    container = _FakeContainer(chunks=[b"half"], status=2, stderr=b"tar: failed\n")
    client = _FakeClient(container)
    out = tmp_path / "seed.tgz"

    with pytest.raises(docker.DockerError, match="exited 2: tar: failed"):
        make_seed.snapshot("seedvol", out, client=client)

    assert not out.exists()
    assert not (tmp_path / "seed.tgz.partial").exists()
    assert ("remove", True) in container.events


def test_snapshot_wraps_docker_exceptions(tmp_path):
    container = _FakeContainer(chunks=[b"half"], fail_wait=DockerException("daemon gone"))
    client = _FakeClient(container)
    out = tmp_path / "seed.tgz"

    with pytest.raises(docker.DockerError, match="daemon gone"):
        make_seed.snapshot("seedvol", out, client=client)

    assert not out.exists()
    assert not (tmp_path / "seed.tgz.partial").exists()
    assert ("remove", True) in container.events
