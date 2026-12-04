"""k3s-cluster-reset.sh: a storage volume with no reset marker has its k3s cluster
state removed before k3s starts, and keeps everything else."""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-cluster-reset.sh"
PRE_START_UNIT = REPO / "ansible/guest/roles/k3s/files/k3s-pre-start.service"

CLUSTER_STATE = [
    "server/db/state.db",
    "server/tls/client-ca.key",
    "server/tls/service.key",
    "server/cred/passwd",
    "server/token",
    "server/agent-token",
    "server/node-token",
    "agent/client-kubelet.crt",
    "agent/client-kubelet.key",
    "agent/kubelet.kubeconfig",
    "init-markers/charts-installed",
    "init-markers/charts/10-gpu-operator",
]
KEPT = [
    "agent/etc/containerd/config.toml.tmpl",
    "agent/images/mirrored-pause.tar",
    "agent/containerd/io.containerd.content.v1.content/blob",
    "server/manifests/coredns.yaml",
]


@pytest.fixture
def volume(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("required tool not available: bash")
    data = tmp_path / "k3s"
    config = tmp_path / "rancher"
    marker = tmp_path / "markers" / "cluster-reset.done"
    config.mkdir()

    def seed(paths):
        for rel in paths:
            path = data / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rel)

    def run():
        return subprocess.run(
            ["bash", str(SCRIPT), str(data), str(config), str(marker)],
            capture_output=True,
            text=True,
        )

    run.data, run.config, run.marker, run.seed = data, config, marker, seed
    return run


def test_volume_with_earlier_cluster_state_is_reset(volume):
    volume.seed(CLUSTER_STATE + KEPT)
    (volume.config / "k3s.yaml").write_text("kubeconfig")
    (volume.config / "registries.yaml").write_text("registries")

    result = volume()

    assert result.returncode == 0, result.stderr
    assert [rel for rel in CLUSTER_STATE if (volume.data / rel).exists()] == []
    assert not (volume.data / "init-markers").exists()
    assert not (volume.config / "k3s.yaml").exists()
    assert [rel for rel in KEPT if not (volume.data / rel).is_file()] == []
    assert (volume.config / "registries.yaml").is_file()
    assert volume.marker.is_file()


def test_fresh_volume_gets_the_marker_and_loses_nothing(volume):
    volume.seed(KEPT)

    result = volume()

    assert result.returncode == 0, result.stderr
    assert "Removed 0 cluster state path(s)" in result.stdout
    assert [rel for rel in KEPT if not (volume.data / rel).is_file()] == []
    assert volume.marker.is_file()


def test_marker_leaves_the_cluster_state_alone(volume):
    volume.seed(CLUSTER_STATE)
    volume.marker.parent.mkdir(parents=True)
    volume.marker.write_text("earlier boot\n")

    result = volume()

    assert result.returncode == 0, result.stderr
    assert "nothing to do" in result.stdout
    assert [rel for rel in CLUSTER_STATE if not (volume.data / rel).exists()] == []


def test_state_that_cannot_be_removed_exits_nonzero_without_a_marker(volume, tmp_path):
    volume.seed(CLUSTER_STATE)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "rm"
    stub.write_text("#!/usr/bin/env bash\nexit 0\n")
    stub.chmod(0o755)

    result = subprocess.run(
        ["bash", str(SCRIPT), str(volume.data), str(volume.config), str(volume.marker)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "still present" in result.stdout
    assert not volume.marker.exists()


def test_pre_start_unit_resets_before_the_assets_sync_and_the_config_step():
    lines = PRE_START_UNIT.read_text().splitlines()
    reset = lines.index("ExecStartPre=/usr/local/bin/k3s-cluster-reset.sh")
    sync = lines.index("ExecStartPre=/usr/local/bin/k3s-sync-containerd-assets.sh")
    assert reset < sync < lines.index("ExecStart=/usr/local/bin/k3s-pre-start.sh")
