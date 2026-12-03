"""Tests for 02-chart-values.sh and the Chutes chart's values generator.

Before the first-boot chart install, each generator in <charts>/values.d/ is run and its output
written to <generated dir>/<spec name>.yaml. Nothing is generated once the charts are installed.
"""

import json
import os
import subprocess

from conftest import REPO

RUNNER = "ansible/guest/roles/k3s/files/cluster-init/02-chart-values.sh"
GENERATOR = (
    REPO / "ansible/guest/roles/chutes-gpu/files/charts/values.d/chutes-miner-gpu.sh"
)
REQUIRE = ("bash", "jq")


def _setup(shell):
    charts = shell.tmp / "charts"
    (charts / "values.d").mkdir(parents=True)
    markers = shell.tmp / "markers"
    markers.mkdir()
    generated = shell.tmp / "generated"
    env = {
        "CHARTS_DIR": str(charts),
        "MARKER_DIR": str(markers),
        "GENERATED_VALUES_DIR": str(generated),
        "LOG_FILE": str(shell.tmp / "log.txt"),
    }
    return charts, markers, generated, env


def _generator(charts, name, body):
    (charts / "values.d" / f"{name}.sh").write_text(body)


def test_each_generator_writes_a_values_file_named_after_its_chart(shell):
    charts, _, generated, env = _setup(shell)
    _generator(charts, "10-alpha", "echo 'a: 1'\n")
    _generator(charts, "30-gamma", "echo 'g: 3'\n")

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in generated.iterdir()) == [
        "10-alpha.yaml",
        "30-gamma.yaml",
    ]
    assert (generated / "30-gamma.yaml").read_text() == "g: 3\n"
    assert (generated.stat().st_mode & 0o077) == 0
    assert ((generated / "30-gamma.yaml").stat().st_mode & 0o077) == 0


def test_nothing_is_generated_once_the_charts_are_installed(shell):
    charts, markers, generated, env = _setup(shell)
    _generator(charts, "10-alpha", "echo 'a: 1'\n")
    (markers / "charts-installed").write_text("earlier boot\n")

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert not generated.exists()


def test_values_left_from_an_earlier_run_are_replaced(shell):
    charts, _, generated, env = _setup(shell)
    generated.mkdir()
    (generated / "99-stale.yaml").write_text("old: true\n")
    _generator(charts, "10-alpha", "echo 'a: 1'\n")

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert [p.name for p in generated.iterdir()] == ["10-alpha.yaml"]


def test_failing_generator_leaves_no_file_and_exits_nonzero(shell):
    charts, _, generated, env = _setup(shell)
    _generator(charts, "10-alpha", "echo 'partial: output'\nexit 1\n")
    _generator(charts, "20-beta", "echo 'b: 2'\n")

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert [p.name for p in generated.iterdir()] == ["20-beta.yaml"]


def test_generator_with_no_output_counts_as_failed(shell):
    charts, _, generated, env = _setup(shell)
    _generator(charts, "10-alpha", "exit 0\n")

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert list(generated.iterdir()) == []


def test_no_generators_is_not_an_error(shell):
    _, _, generated, env = _setup(shell)

    result = shell.run(RUNNER, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert list(generated.iterdir()) == []


def _generate(creds):
    return subprocess.run(
        ["bash", str(GENERATOR)],
        env={**os.environ, "CREDENTIALS_DIR": str(creds)},
        capture_output=True,
        text=True,
    )


def test_chutes_generator_emits_the_seed_credentials(tmp_path):
    (tmp_path / "miner-ss58").write_text("5Fss58")
    (tmp_path / "miner-seed").write_text('0xseed"with quote')

    result = _generate(tmp_path)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "minerCredentials": {"ss58Address": "5Fss58", "secretSeed": '0xseed"with quote'}
    }


def test_chutes_generator_emits_the_private_key_credentials(tmp_path):
    (tmp_path / "miner-ss58").write_text("5Fss58")
    (tmp_path / "miner-private-key").write_text("0xprivate")

    result = _generate(tmp_path)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "minerCredentials": {"ss58Address": "5Fss58", "privateKey": "0xprivate"}
    }


def test_chutes_generator_fails_without_exactly_one_key(tmp_path):
    (tmp_path / "miner-ss58").write_text("5Fss58")
    assert _generate(tmp_path).returncode == 1
    (tmp_path / "miner-seed").write_text("s")
    (tmp_path / "miner-private-key").write_text("k")
    assert _generate(tmp_path).returncode == 1


def test_chutes_generator_fails_without_the_address(tmp_path):
    (tmp_path / "miner-seed").write_text("s")

    result = _generate(tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
