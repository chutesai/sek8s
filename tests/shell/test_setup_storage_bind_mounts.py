"""setup-storage-bind-mounts.sh refuses a storage volume whose directories are links.

Every step of the script (mkdir -p, find -delete, rsync --delete, cp, mount --bind, chown/chmod -R)
would follow a link off the volume, so a link anywhere on a path it uses stops it before any of
them runs. The shipped script's absolute paths are rewritten into a temporary root in a copy;
mount, mountpoint, chown and logger are stubs that record their calls.
"""

import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ansible/guest/roles/cache-volume/files/setup-storage-bind-mounts.sh"

# mountpoint: the storage volume is mounted; the bind targets are not yet.
MOUNTPOINT_STUB = '[ "${@: -1}" = "$STORAGE" ]'


@pytest.fixture
def storage(shell):
    root = shell.tmp / "root"
    text = SCRIPT.read_text()
    for prefix in ("/cache/storage", "/var/lib/", "/etc/"):
        assert prefix in text
        text = text.replace(prefix, f"{root}{prefix}")
    script = shell.tmp / "setup-storage-bind-mounts.sh"
    script.write_text(text)

    base = root / "cache/storage"
    base.mkdir(parents=True)
    for image_dir in (
        "var/lib/rancher/k3s/server/manifests",
        "var/lib/kubelet/seccomp",
    ):
        (root / image_dir).mkdir(parents=True)
        (root / image_dir / "from-image").write_text("image")
    (root / "etc/rancher/k3s").mkdir(parents=True)
    (root / "etc/rancher/k3s/registries.yaml").write_text("mirrors: {}")
    (root / "etc/admission-controller/certs").mkdir(parents=True)

    record = shell.tmp / "calls.log"
    shell.stub("mountpoint", MOUNTPOINT_STUB)
    shell.stub("mount", 'echo "mount $*" >> "$RECORD"')
    shell.stub("chown", 'echo "chown $*" >> "$RECORD"')
    shell.stub("logger", "true")

    outside = shell.tmp / "outside"
    outside.mkdir()
    (outside / "keep").write_text("not the volume's")
    outside.chmod(0o700)

    def run():
        result = shell.run(
            str(script), env={"STORAGE": str(base), "RECORD": str(record)}
        )
        calls = record.read_text().splitlines() if record.exists() else []
        return result, calls

    run.base, run.outside = base, outside
    return run


def test_a_clean_volume_is_synced_and_bound(storage):
    result, calls = storage()

    assert result.returncode == 0, result.stdout + result.stderr
    assert (storage.base / "k3s/server/manifests/from-image").read_text() == "image"
    assert (
        storage.base / "rancher-config/registries.yaml"
    ).read_text() == "mirrors: {}"
    assert sum(c.startswith("mount --bind") for c in calls) == 5


@pytest.mark.parametrize(
    "link",
    [
        "chutes-agent",
        "kubelet",
        "k3s/server",
        "k3s/server/manifests",
        "admission-controller-certs",
        ".sync-markers",
    ],
)
def test_a_linked_storage_directory_stops_the_script_first(storage, link):
    path = storage.base / link
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(storage.outside)

    result, calls = storage()

    assert result.returncode != 0
    assert "is not a directory" in result.stdout
    assert calls == []
    assert (storage.outside / "keep").read_text() == "not the volume's"
    assert storage.outside.stat().st_mode & 0o777 == 0o700


def test_a_file_in_place_of_a_storage_directory_stops_the_script(storage):
    (storage.base / "rancher-config").write_text("not a directory")

    result, calls = storage()

    assert result.returncode != 0
    assert calls == []


def test_a_linked_registries_file_is_refused(storage):
    (storage.base / "rancher-config").mkdir()
    (storage.base / "rancher-config/registries.yaml").symlink_to(
        storage.outside / "keep"
    )

    result, calls = storage()

    assert result.returncode != 0
    assert calls == []
    assert (storage.outside / "keep").read_text() == "not the volume's"


@pytest.mark.parametrize("target", ["dangling", "existing"])
def test_a_linked_sync_marker_stops_the_script_first(storage, target):
    """A dangling link would be created by touch; a link to a file would skip the sync."""
    markers = storage.base / ".sync-markers"
    markers.mkdir()
    pointee = storage.outside / ("created" if target == "dangling" else "keep")
    (markers / "k3s.done").symlink_to(pointee)

    result, calls = storage()

    assert result.returncode != 0
    assert "is a link" in result.stdout
    assert calls == []
    assert not (storage.outside / "created").exists()


def test_only_single_link_files_and_directories_stay_in_chutes_agent(storage):
    """The chown hands chutes-agent to the agent pod; a hard link would hand over the other name."""
    agent = storage.base / "chutes-agent"
    (agent / "state").mkdir(parents=True)
    (agent / "state/config.json").write_text("{}")
    (agent / "linked").hardlink_to(storage.outside / "keep")
    os.mkfifo(agent / "fifo")

    result, _ = storage()

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(str(p.relative_to(agent)) for p in agent.rglob("*")) == [
        "state",
        "state/config.json",
    ]
    assert (storage.outside / "keep").read_text() == "not the volume's"
    assert (storage.outside / "keep").stat().st_nlink == 1


def test_an_altered_openssl_cnf_is_replaced_even_with_the_same_size_and_time(storage):
    """openssl.cnf can load a provider module; the storage copy must be the image's."""
    image = storage.base.parent.parent / "etc/admission-controller/certs/openssl.cnf"
    image.write_text("[req]\ndistinguished_name = dn\n")
    stored = storage.base / "admission-controller-certs/openssl.cnf"
    stored.parent.mkdir(parents=True)
    stored.write_text("[req]\ndistinguished_name = XX\n")
    st = image.stat()
    os.utime(stored, ns=(st.st_atime_ns, st.st_mtime_ns))

    result, _ = storage()

    assert result.returncode == 0, result.stdout + result.stderr
    assert stored.read_text() == image.read_text()


@pytest.mark.parametrize("which", ["registries-fifo", "marker-directory"])
def test_a_marker_or_registries_file_that_is_not_a_regular_file_stops_the_script(
    storage, which
):
    """A FIFO would block the boot; a directory as a marker would re-sync k3s on every boot."""
    if which == "registries-fifo":
        (storage.base / "rancher-config").mkdir()
        os.mkfifo(storage.base / "rancher-config/registries.yaml")
    else:
        (storage.base / ".sync-markers/k3s.done").mkdir(parents=True)

    result, calls = storage()

    assert result.returncode != 0
    assert "not a regular file" in result.stdout
    assert calls == []
