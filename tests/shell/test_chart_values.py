"""Tests for 02-chart-values.sh and the Chutes chart's values generator.

Before the chart install at boot, each generator in <charts>/values.d/ is run and its output
written to <generated dir>/<spec name>.yaml. Nothing is generated once the charts are installed.
"""

import json
import os
import subprocess

import pytest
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
    (markers / "charts-installed").write_text("earlier run\n")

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


def _generate(staged_dir):
    return subprocess.run(
        ["bash", str(GENERATOR)],
        env={**os.environ, "STAGED_DIR": str(staged_dir)},
        capture_output=True,
        text=True,
    )


def _creds(tmp_path, **fields):
    """Stage the credentials file; returns the staging directory."""
    (tmp_path / "miner-credentials.json").write_text(json.dumps(fields))
    return tmp_path


def test_chutes_generator_emits_the_seed_credentials(tmp_path):
    result = _generate(_creds(tmp_path, ss58="5Fss58", seed='0xseed"with quote'))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "minerCredentials": {"ss58Address": "5Fss58", "secretSeed": '0xseed"with quote'}
    }


def test_chutes_generator_emits_the_private_key_credentials(tmp_path):
    result = _generate(_creds(tmp_path, ss58="5Fss58", privateKey="0xprivate"))

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "minerCredentials": {"ss58Address": "5Fss58", "privateKey": "0xprivate"}
    }


@pytest.mark.parametrize(
    "fields",
    [
        {"ss58": "5Fss58"},
        {"ss58": "5Fss58", "seed": "s", "privateKey": "p"},
        {"seed": "s"},
    ],
    ids=["no-key", "both-keys", "no-ss58"],
)
def test_chutes_generator_refuses_credentials_without_ss58_and_one_key(
    tmp_path, fields
):
    result = _generate(_creds(tmp_path, **fields))

    assert result.returncode != 0
    assert "minerCredentials" not in result.stdout


def test_chutes_generator_fails_when_nothing_was_staged(tmp_path):
    result = _generate(tmp_path / "absent")

    assert result.returncode != 0
    assert result.stdout == ""
