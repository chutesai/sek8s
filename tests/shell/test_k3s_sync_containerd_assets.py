"""k3s-sync-containerd-assets.sh: the containerd config template and the preloaded image
archives in the k3s data directory follow the VM image on every boot."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-sync-containerd-assets.sh"
PRE_START_UNIT = REPO / "ansible/guest/roles/k3s/files/k3s-pre-start.service"
TMPL = "config.toml.tmpl"
PLACED_TMPL = f"etc/containerd/{TMPL}"


@pytest.fixture
def run(tmp_path):
    for tool in ("bash", "rsync"):
        if shutil.which(tool) is None:
            pytest.skip(f"required tool not available: {tool}")
    source = tmp_path / "image-assets"
    agent = tmp_path / "k3s-agent"
    (source / "images").mkdir(parents=True)
    (source / TMPL).write_text('sandbox = "repo@sha256:new"\n')
    (source / "images/mirrored-pause.tar").write_text("archive-1")

    def _run(path_prefix=None):
        env = dict(os.environ)
        if path_prefix:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
        return subprocess.run(
            ["bash", str(SCRIPT), str(source), str(agent)],
            env=env,
            capture_output=True,
            text=True,
        )

    _run.source, _run.agent = source, agent
    return _run


def test_volume_from_another_image_gets_this_images_copies(run):
    (run.agent / "etc/containerd").mkdir(parents=True)
    (run.agent / PLACED_TMPL).write_text('sandbox = "repo:tag"\n')

    result = run()

    assert result.returncode == 0, result.stderr
    assert (run.agent / PLACED_TMPL).read_text() == (run.source / TMPL).read_text()
    assert (run.agent / "images/mirrored-pause.tar").read_text() == "archive-1"
    assert "Updated" in result.stdout


def test_fresh_volume_is_synced(run):
    result = run()

    assert result.returncode == 0, result.stderr
    assert (run.agent / PLACED_TMPL).is_file()
    assert (run.agent / "images/mirrored-pause.tar").is_file()


def test_matching_copies_are_left_alone(run):
    assert run().returncode == 0
    before = (run.agent / PLACED_TMPL).stat().st_mtime_ns

    result = run()

    assert result.returncode == 0, result.stderr
    assert "already matches" in result.stdout
    assert (run.agent / PLACED_TMPL).stat().st_mtime_ns == before


def test_copies_that_differ_by_content_are_replaced_every_run(run):
    assert run().returncode == 0
    # Same size as the image's copy, so only a content comparison tells them apart.
    (run.agent / "images/mirrored-pause.tar").write_text("archive-X")
    (run.agent / PLACED_TMPL).write_text('sandbox = "repo@sha256:old"\n')

    result = run()

    assert result.returncode == 0, result.stderr
    assert (run.agent / "images/mirrored-pause.tar").read_text() == "archive-1"
    assert (run.agent / PLACED_TMPL).read_text() == (run.source / TMPL).read_text()


def test_archives_the_image_does_not_ship_are_removed(run):
    assert run().returncode == 0
    (run.agent / "images/previous.tar").write_text("archive-0")
    (run.agent / "images/.hidden.tar").write_text("archive-0")

    result = run()

    assert result.returncode == 0, result.stderr
    names = sorted(p.name for p in (run.agent / "images").iterdir())
    assert names == ["mirrored-pause.tar"]


def test_import_cache_is_removed_so_the_archives_are_imported_again(run):
    assert run().returncode == 0
    (run.agent / "images/.cache.json").write_text('{"mirrored-pause.tar": {}}')

    result = run()

    assert result.returncode == 0, result.stderr
    assert not (run.agent / "images/.cache.json").exists()


def test_missing_template_in_the_image_exits_nonzero(run):
    (run.source / TMPL).unlink()

    result = run()

    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_failed_sync_exits_nonzero(run, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "rsync"
    stub.write_text("#!/usr/bin/env bash\nexit 23\n")
    stub.chmod(0o755)

    result = run(path_prefix=bin_dir)

    assert result.returncode == 1
    assert "ERROR" in result.stdout


def test_pre_start_unit_runs_the_sync_before_the_config_step():
    lines = PRE_START_UNIT.read_text().splitlines()
    sync = lines.index("ExecStartPre=/usr/local/bin/k3s-sync-containerd-assets.sh")
    assert sync < lines.index("ExecStart=/usr/local/bin/k3s-pre-start.sh")
