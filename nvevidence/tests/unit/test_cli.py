"""The CLI gathers GPU evidence (``gpus``) or NVSwitch evidence (``switches``); only GPU evidence
may not be empty."""

import json
from unittest.mock import patch

from typer.testing import CliRunner

from chutes_nvevidence.cli import app

NONCE = "a" * 64


def _run(command, gather, evidence):
    with patch(f"chutes_nvevidence.cli.NvClient.{gather}", return_value=evidence) as gathered:
        result = CliRunner().invoke(app, [command, "--name", "n", "--nonce", NONCE])
    return result, gathered


def test_gpu_evidence_is_printed():
    result, gather = _run("gpus", "gather_gpu_evidence", [{"evidence": "g"}])

    assert result.exit_code == 0
    assert json.loads(result.stdout.splitlines()[-1]) == [{"evidence": "g"}]
    gather.assert_called_once_with("n", NONCE)


def test_empty_gpu_evidence_fails():
    result, _ = _run("gpus", "gather_gpu_evidence", [])

    assert result.exit_code == 1


def test_switch_evidence_is_printed():
    result, gather = _run("switches", "gather_switch_evidence", [{"evidence": "s"}])

    assert result.exit_code == 0
    assert json.loads(result.stdout.splitlines()[-1]) == [{"evidence": "s"}]
    gather.assert_called_once_with("n", NONCE)


def test_a_host_without_switches_prints_an_empty_list():
    result, _ = _run("switches", "gather_switch_evidence", [])

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-1] == "[]"


def test_an_invalid_nonce_gathers_nothing():
    with patch("chutes_nvevidence.cli.NvClient.gather_switch_evidence") as gather:
        result = CliRunner().invoke(app, ["switches", "--name", "n", "--nonce", "short"])

    assert result.exit_code == 1
    gather.assert_not_called()
