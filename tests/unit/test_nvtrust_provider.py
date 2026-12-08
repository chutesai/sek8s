"""NvEvidenceProvider: GPU and NVSwitch evidence from the chutes-nvevidence commands."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sek8s.exceptions import NvTrustException
from sek8s.providers.nvtrust import NvEvidence, NvEvidenceProvider

GPUS = ["GPU-a", "GPU-b"]
GPU_EVIDENCE = json.dumps([{"evidence": "a"}, {"evidence": "b"}])
SWITCH_EVIDENCE = json.dumps([{"evidence": "s"}])


def _process(stdout: str, returncode: int = 0):
    process = MagicMock(returncode=returncode)
    process.wait = AsyncMock()
    process.stdout.read = AsyncMock(return_value=f"log line\n{stdout}\n".encode())
    process.stderr.read = AsyncMock(return_value=b"boom")
    return process


def _commands(gpus=GPU_EVIDENCE, switches=SWITCH_EVIDENCE, failing=None):
    """chutes-nvevidence, printing ``gpus`` or ``switches`` for its command; ``failing``
    exits 1."""

    async def run(*argv, **_):
        command = argv[1]
        if command == failing:
            return _process("", 1)
        return _process({"gpus": gpus, "switches": switches}[command])

    return patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=run))


@pytest.fixture
def provider():
    with patch.object(NvEvidenceProvider, "_get_gpu_ids", return_value=GPUS):
        yield NvEvidenceProvider()


@pytest.mark.asyncio
async def test_gpu_and_switch_evidence_are_gathered_with_the_same_nonce(provider):
    with _commands() as run:
        evidence = await provider.get_evidence("node", "n" * 64)

    assert evidence == NvEvidence(gpu=GPU_EVIDENCE, nvswitch=SWITCH_EVIDENCE)
    assert [call.args for call in run.await_args_list] == [
        ("chutes-nvevidence", "gpus", "--name", "node", "--nonce", "n" * 64),
        ("chutes-nvevidence", "switches", "--name", "node", "--nonce", "n" * 64),
    ]


@pytest.mark.asyncio
async def test_gpu_evidence_is_filtered_to_the_gpus_asked_for(provider):
    with _commands():
        evidence = await provider.get_evidence("node", "n" * 64, ["GPU-b"])

    assert evidence.gpu == json.dumps([{"evidence": "b"}])


@pytest.mark.asyncio
async def test_no_gpus_means_no_gpu_evidence_but_switches_are_still_gathered(provider):
    with _commands() as run:
        evidence = await provider.get_evidence("node", "n" * 64, [])

    assert evidence == NvEvidence(gpu="[]", nvswitch=SWITCH_EVIDENCE)
    assert [call.args[1] for call in run.await_args_list] == ["switches"]


@pytest.mark.asyncio
async def test_a_gpu_the_host_does_not_have_is_refused(provider):
    with _commands():
        with pytest.raises(NvTrustException, match="Unknown GPUs: GPU-c"):
            await provider.get_evidence("node", "n" * 64, ["GPU-a", "GPU-c"])


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["gpus", "switches"])
async def test_a_failed_command_is_reported(provider, failing):
    with _commands(failing=failing):
        with pytest.raises(NvTrustException, match=f"{failing} evidence"):
            await provider.get_evidence("node", "n" * 64)
