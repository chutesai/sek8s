import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Optional

import pynvml
from loguru import logger

from sek8s.exceptions import NvTrustException


@dataclass(frozen=True)
class NvEvidence:
    """GPU and NVSwitch evidence gathered with one nonce, each the JSON chutes-nvevidence
    printed."""

    gpu: str
    nvswitch: str


class NvEvidenceProvider:
    """GPU and NVSwitch evidence from the chutes-nvevidence commands."""

    def __init__(self, timeout: float):
        self._timeout = timeout

    def __enter__(self):
        pynvml.nvmlInit()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            pynvml.nvmlShutdown()
        except Exception as e:
            logger.warning(f"nvmlShutdown failed: {e}")

        return False

    async def get_evidence(
        self, name: str, nonce: str, gpu_ids: list[str] | None = None
    ) -> NvEvidence:
        """GPU evidence for ``gpu_ids`` (every GPU when None; none when empty), and NVSwitch
        evidence for every switch the guest has (``[]`` on a host without any)."""
        gpu = "[]"
        if gpu_ids != []:
            gpu = self._filter_evidence(
                await self._gather("gpus", name, nonce), gpu_ids
            )
        nvswitch = await self._gather("switches", name, nonce)
        return NvEvidence(gpu=gpu, nvswitch=nvswitch)

    async def _gather(self, command: str, name: str, nonce: str) -> str:
        """The evidence ``chutes-nvevidence <command>`` prints."""
        try:
            result = await asyncio.create_subprocess_exec(
                *["chutes-nvevidence", command, "--name", name, "--nonce", nonce],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd="/var/log/attestation-service",
            )

            # communicate() reads both pipes while waiting: a child whose output outgrows a pipe
            # blocks until it is read.
            try:
                stdout, stderr = await asyncio.wait_for(
                    result.communicate(), self._timeout
                )
            except asyncio.TimeoutError:
                result.kill()
                await result.wait()
                raise NvTrustException(
                    f"{command} evidence timed out after {self._timeout:.0f}s"
                )

            if result.returncode == 0:
                output_str = stdout.decode()

                # Get the last non-empty line
                lines = [
                    line for line in output_str.strip().split("\n") if line.strip()
                ]
                if not lines:
                    raise NvTrustException("No output from evidence command")

                logger.info(f"Successfully gathered {command} evidence")
                return lines[-1]
            else:
                logger.error(f"Failed to gather {command} evidence:{stderr!r}")
                raise NvTrustException("Failed to gather evidence.")
        except Exception as e:
            logger.error(f"Unexpected error gathering {command} evidence:{e}")
            raise NvTrustException(f"Unexpected error gathering {command} evidence.")

    def _filter_evidence(self, evidence: str, target_gpu_ids: Optional[list[str]]):
        filtered_evidence = evidence
        if target_gpu_ids:
            formatted_targets = [
                gpu_id if gpu_id.startswith("GPU") else f"GPU-{str(uuid.UUID(gpu_id))}"
                for gpu_id in target_gpu_ids
            ]
            if formatted_targets:
                evidence_list = json.loads(evidence)
                all_gpu_uids = self._get_gpu_ids()
                missing = set(formatted_targets) - set(all_gpu_uids)
                if missing:
                    raise NvTrustException(
                        f"Unknown GPUs: {', '.join(sorted(missing))}"
                    )
                # As sets: a repeated ID must not count towards "every GPU".
                if set(formatted_targets) != set(all_gpu_uids):
                    target_indices = [
                        idx
                        for idx, gpu_id in enumerate(all_gpu_uids)
                        if gpu_id in formatted_targets
                    ]
                    target_evidence = [evidence_list[idx] for idx in target_indices]
                    filtered_evidence = json.dumps(target_evidence)

        return filtered_evidence

    def _get_gpu_ids(self):
        device_count = pynvml.nvmlDeviceGetCount()

        gpu_uids = []
        for i in range(device_count):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            gpu_uids.append(pynvml.nvmlDeviceGetUUID(handle))

        return gpu_uids
