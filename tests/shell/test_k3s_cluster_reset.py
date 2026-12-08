"""k3s-cluster-reset.sh: before k3s starts, the k3s data, config and kubelet directories on the
storage volume hold only what this boot placed there or must keep, on every boot."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-cluster-reset.sh"
PRE_START_UNIT = REPO / "ansible/guest/roles/k3s/files/k3s-pre-start.service"

# Entries under the names the script keeps.
KEPT = {
    "data": [
        "server/manifests/coredns.yaml",
        "agent/images/mirrored-pause.tar",
        "agent/containerd/io.containerd.content.v1.content/blob",
    ],
    "config": ["registries.yaml"],
    "kubelet": ["seccomp/profile.json"],
}
# Examples of entries outside the keep-list, which the script removes without naming them:
# the leftovers a prior writer could plant, plus arbitrary names.
NOT_LISTED = {
    "data": [
        "server/db/state.db",
        "server/tls/client-ca.key",
        "server/cred/passwd",
        "server/token",
        "server/static/charts/traefik.tgz",
        "server/.hidden",
        "agent/client-kubelet.key",
        "agent/kubelet.kubeconfig",
        "agent/pod-manifests/static.yaml",
        "agent/etc/containerd/config.toml.tmpl",
        "agent/etc/containerd/config-v3.toml.tmpl",
        "agent/etc/cni/net.d/00-first.conflist",
        "data/abc123/bin/k3s",
        "data/abc123/bin/runc",
        "init-markers/charts-installed",
        "credentials/miner-seed",
        "unexpected/file",
    ],
    "config": [
        "k3s.yaml",
        "config.yaml",
        "config.yaml.d/99-extra.yaml",
        "kubelet.conf.d/99-extra.conf",
        ".hidden",
    ],
    "kubelet": [
        "pods/uid/volumes/data",
        "checkpoints/checkpoint.tar",
        "device-plugins/kubelet_internal_checkpoint",
        "cpu_manager_state",
    ],
}


@pytest.fixture
def volume(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("required tool not available: bash")
    dirs = {name: tmp_path / name for name in ("data", "config", "kubelet")}
    for path in dirs.values():
        path.mkdir()

    def seed(paths):
        for name, rels in paths.items():
            for rel in rels:
                path = dirs[name] / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(rel)

    def present(paths):
        return [
            f"{name}/{rel}"
            for name, rels in paths.items()
            for rel in rels
            if (dirs[name] / rel).exists()
        ]

    def run(env=None):
        return subprocess.run(
            [
                "bash",
                str(SCRIPT),
                str(dirs["data"]),
                str(dirs["config"]),
                str(dirs["kubelet"]),
            ],
            capture_output=True,
            text=True,
            env=env,
        )

    run.dirs, run.seed, run.present = dirs, seed, present
    return run


def _count(paths):
    return sum(len(rels) for rels in paths.values())


def test_everything_outside_the_keep_list_is_removed(volume):
    volume.seed(KEPT)
    volume.seed(NOT_LISTED)

    result = volume()

    assert result.returncode == 0, result.stderr
    assert volume.present(NOT_LISTED) == []
    assert len(volume.present(KEPT)) == _count(KEPT)


def test_removed_directories_are_gone_not_emptied(volume):
    volume.seed(NOT_LISTED)

    assert volume().returncode == 0

    data = volume.dirs["data"]
    assert sorted(p.name for p in data.iterdir()) == ["agent", "server"]
    assert list((data / "agent").iterdir()) == []
    assert list((data / "server").iterdir()) == []
    assert list(volume.dirs["config"].iterdir()) == []
    assert list(volume.dirs["kubelet"].iterdir()) == []


def test_volume_holding_only_kept_entries_loses_nothing(volume):
    volume.seed(KEPT)

    result = volume()

    assert result.returncode == 0, result.stderr
    assert "Removed 0 path(s)" in result.stdout
    assert len(volume.present(KEPT)) == _count(KEPT)


def test_empty_and_missing_directories_are_accepted(volume):
    shutil.rmtree(volume.dirs["kubelet"])

    result = volume()

    assert result.returncode == 0, result.stderr


def test_leftovers_are_removed_again_on_a_later_boot(volume):
    volume.seed(NOT_LISTED)
    assert volume().returncode == 0
    volume.seed(NOT_LISTED)

    result = volume()

    assert result.returncode == 0, result.stderr
    assert volume.present(NOT_LISTED) == []


def test_a_removed_symlink_is_unlinked_without_touching_its_target(volume, tmp_path):
    outside = tmp_path / "outside"
    (outside / "bin").mkdir(parents=True)
    (outside / "bin/k3s").write_text("binary")
    (volume.dirs["data"] / "data").symlink_to(outside)

    result = volume()

    assert result.returncode == 0, result.stderr
    assert not (volume.dirs["data"] / "data").is_symlink()
    assert (outside / "bin/k3s").read_text() == "binary"


@pytest.mark.parametrize(
    "where, rel",
    [
        ("data", "agent/containerd"),
        ("data", "server/manifests"),
        ("data", "agent"),
        ("config", "registries.yaml"),
        ("kubelet", "seccomp"),
    ],
)
def test_a_kept_entry_that_is_a_symlink_stops_the_boot(volume, tmp_path, where, rel):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("outside")
    link = volume.dirs[where] / rel
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside / "file" if rel == "registries.yaml" else outside)

    result = volume()

    assert result.returncode == 1
    assert "is a symbolic link" in result.stdout
    assert (outside / "file").read_text() == "outside"


@pytest.mark.parametrize(
    "where, rel, make_dir",
    [("config", "registries.yaml", True), ("data", "agent/containerd", False)],
)
def test_a_kept_entry_of_the_wrong_type_stops_the_boot(volume, where, rel, make_dir):
    path = volume.dirs[where] / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if make_dir:
        path.mkdir()
    else:
        path.write_text("not a directory")

    result = volume()

    assert result.returncode == 1
    assert "is not a" in result.stdout


def test_a_directory_argument_that_is_a_symlink_stops_the_boot(volume, tmp_path):
    shutil.rmtree(volume.dirs["config"])
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep-me").write_text("x")
    volume.dirs["config"].symlink_to(target)

    result = volume()

    assert result.returncode == 1
    assert (target / "keep-me").exists()


def test_an_entry_that_cannot_be_removed_stops_the_boot(volume, tmp_path):
    volume.seed(NOT_LISTED)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "rm"
    stub.write_text("#!/usr/bin/env bash\nexit 0\n")
    stub.chmod(0o755)

    result = volume(env={"PATH": f"{bin_dir}:/usr/bin:/bin"})

    assert result.returncode == 1
    assert "still present" in result.stdout


def test_pre_start_unit_resets_before_the_assets_sync_and_the_config_step():
    lines = PRE_START_UNIT.read_text().splitlines()
    reset = lines.index("ExecStartPre=/usr/local/bin/k3s-cluster-reset.sh")
    images = lines.index("ExecStartPre=/usr/local/bin/k3s-image-store-reset.sh")
    sync = lines.index("ExecStartPre=/usr/local/bin/k3s-sync-containerd-assets.sh")
    assert (
        reset < images < sync < lines.index("ExecStart=/usr/local/bin/k3s-pre-start.sh")
    )
