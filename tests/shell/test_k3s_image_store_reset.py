"""k3s-image-store-reset.sh: before k3s starts, the image store is replaced by one holding only the
content blobs whose sha256 matches their name; containerd's metadata, unpacked layers and every
other state directory are removed without running containerd. A store reached through a symlink is
refused, and a hash run that does not cover every blob stops the boot.

The script runs as a copy with its store path under tmp_path.
"""

import hashlib

import pytest
from conftest import REPO

SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-image-store-reset.sh"
CONTENT = "io.containerd.content.v1.content/blobs/sha256"


def _blob(blobs, content, name=None):
    digest = hashlib.sha256(content).hexdigest()
    (blobs / (name or digest)).write_bytes(content)
    return name or digest


@pytest.fixture
def store(shell):
    root = shell.tmp / "containerd"
    (root / "io.containerd.metadata.v1.bolt").mkdir(parents=True)
    (root / "io.containerd.metadata.v1.bolt/meta.db").write_text("db")
    (root / "io.containerd.snapshotter.v1.overlayfs/snapshots/1/fs").mkdir(parents=True)
    (root / "io.containerd.content.v1.content/ingest/x").mkdir(parents=True)
    (root / "io.containerd.grpc.v1.cri/containers").mkdir(parents=True)
    (root / "containerd.log").write_text("log")
    blobs = root / CONTENT
    blobs.mkdir(parents=True)

    text = SCRIPT.read_text()
    old = "ROOT=/var/lib/rancher/k3s/agent/containerd"
    assert old in text
    script = shell.tmp / "k3s-image-store-reset.sh"
    script.write_text(text.replace(old, f"ROOT={root}"))

    def _run(**env):
        return shell.run(str(script), env=env)

    _run.root, _run.blobs = root, blobs
    return _run


def _tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_only_verified_blobs_are_kept(store):
    good = _blob(store.blobs, b"layer")
    bad = _blob(store.blobs, b"altered", name=hashlib.sha256(b"original").hexdigest())

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert _tree(store.root) == sorted(
        [
            "io.containerd.content.v1.content",
            "io.containerd.content.v1.content/blobs",
            CONTENT,
            f"{CONTENT}/{good}",
        ]
    )
    assert (store.blobs / good).read_bytes() == b"layer"
    assert f"content sha256:{bad} does not match its name" in result.stdout
    assert "Kept 1 verified blob(s); removed 1 other content entries" in result.stdout
    assert (store.root.stat().st_mode & 0o777) == 0o700
    assert not store.root.with_name("containerd.old").exists()


def test_a_store_without_blobs_is_emptied(store):
    store.blobs.rmdir()

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert _tree(store.root) == [
        "io.containerd.content.v1.content",
        "io.containerd.content.v1.content/blobs",
    ]


def test_nothing_is_done_before_the_store_exists(store, shell):
    root = shell.tmp / "containerd"
    for path in sorted(root.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    root.rmdir()

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing to reset" in result.stdout
    assert not root.exists()


@pytest.mark.parametrize("suffix", ["  ", ".tmp", "-X"])
def test_a_blob_not_named_by_64_hex_digits_is_removed_unhashed(store, suffix):
    content = b"padded"
    _blob(store.blobs, content, name=hashlib.sha256(content).hexdigest() + suffix)
    _blob(store.blobs, b"upper", name=hashlib.sha256(b"upper").hexdigest().upper())

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert list(store.blobs.iterdir()) == []
    assert "removed 2 other content entries" in result.stdout


def test_a_blob_entry_that_is_not_a_regular_file_is_removed_without_following_it(store):
    good = _blob(store.blobs, b"manifest")
    linked = hashlib.sha256(b"pinned manifest").hexdigest()
    (store.blobs / linked).symlink_to(store.blobs / good)
    (store.blobs / "nested").mkdir()

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in store.blobs.iterdir()) == [good]
    assert (store.blobs / good).read_bytes() == b"manifest"


def test_hashes_that_do_not_cover_every_blob_stop_k3s(store, shell):
    _blob(store.blobs, b"one")
    _blob(store.blobs, b"two")
    # A sha256sum that reports only the first file it is given.
    shell.stub("sha256sum", 'shift; exec /usr/bin/sha256sum -- "$1"\n')

    result = store()

    assert result.returncode == 1
    assert "the hashes do not cover every blob" in result.stdout
    assert (store.root / "io.containerd.metadata.v1.bolt/meta.db").exists()


@pytest.mark.parametrize("redirected", ["root", "blobs"])
def test_a_store_reached_through_a_symlink_stops_k3s(store, redirected):
    path = store.root if redirected == "root" else store.blobs
    real = path.with_name(path.name + ".real")
    path.rename(real)
    path.symlink_to(real)

    result = store()

    assert result.returncode == 1
    assert "is reached through a symlink" in result.stdout
    assert path.is_symlink()


@pytest.mark.parametrize("leftover", ["containerd.new", "containerd.old"])
def test_a_swap_interrupted_by_an_earlier_boot_is_discarded(store, leftover):
    stale = store.root.with_name(leftover)
    (stale / CONTENT).mkdir(parents=True)
    _blob(stale / CONTENT, b"unchecked", name="0" * 64)
    good = _blob(store.blobs, b"layer")

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert not stale.exists()
    assert sorted(p.name for p in store.blobs.iterdir()) == [good]


def test_a_leftover_symlink_is_removed_without_following_it(store, shell):
    target = shell.tmp / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("x")
    store.root.with_name("containerd.old").symlink_to(target)

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "keep").read_text() == "x"


def test_a_blob_with_another_name_on_the_volume_is_removed_unhashed(store, shell):
    """The other name could be used to change the blob after its check."""
    good = _blob(store.blobs, b"layer")
    linked = _blob(store.blobs, b"shared layer")
    elsewhere = shell.tmp / "elsewhere"
    elsewhere.hardlink_to(store.blobs / linked)

    result = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in store.blobs.iterdir()) == [good]
    assert elsewhere.read_bytes() == b"shared layer"
    assert f"content entry {linked} is not a single-link regular file" in result.stdout
