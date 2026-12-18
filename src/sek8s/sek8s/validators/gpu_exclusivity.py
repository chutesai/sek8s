"""GPU exclusivity at chute Pod CREATE.

The NVIDIA runtime gives a container the GPUs its ``NVIDIA_VISIBLE_DEVICES`` names whether or not
another container holds them. A new chute Pod is refused while a running chutes container (from
cri-list) holds any GPU it names, including the container of a Pod deleted with --force, which
runs until it exits. Nothing is stored: the Job controller retries a refused Pod with backoff (at
most every 60 s), so it starts once the old container has exited. The chute container must name
its GPUs itself: the runtime also reads the image's environment, which this check cannot see.
"""

import logging
import re
from typing import Dict, Optional, Set

from sek8s.exceptions import WorkloadRuntimeError
from sek8s.validators.base import ValidationResult, ValidatorBase
from sek8s.workload.gpus import gpu_uuids_by_device_number, held_gpus
from sek8s.workload.runtime import read_runtime_state

logger = logging.getLogger(__name__)

CHUTES_NAMESPACE = "chutes"
GPU_ENV = "NVIDIA_VISIBLE_DEVICES"
# Values the runtime gives no GPUs for.
NO_GPUS = {"", "void", "none"}
_GPU_UUID = re.compile(
    r"GPU-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_CONTAINER_FIELDS = ("containers", "initContainers", "ephemeralContainers")
_POD_NAME_LABEL = "io.kubernetes.pod.name"
CHUTE_CONTAINER = "chute"


class GpuRequestError(ValueError):
    """A Pod names its GPUs in a way that cannot be checked."""


class GpuCheckError(Exception):
    """The GPUs held could not be read."""


def requested_gpus(pod: dict) -> Set[str]:
    """The GPU UUIDs the Pod's containers name; refuse anything but UUIDs, void and none."""
    gpus: Set[str] = set()
    spec = pod.get("spec") or {}
    for field in _CONTAINER_FIELDS:
        for container in spec.get(field) or []:
            for env in container.get("env") or []:
                if env.get("name") != GPU_ENV:
                    continue
                if "valueFrom" in env:
                    raise GpuRequestError(
                        f"container '{container.get('name')}' sets {GPU_ENV} from a "
                        "reference; set it to a comma-separated list of GPU UUIDs"
                    )
                gpus |= _gpu_list(container.get("name"), env.get("value") or "")
    return gpus


def chute_container_names_gpus(pod: dict) -> bool:
    """False when the Pod's chute container sets no GPU UUIDs of its own."""
    for container in (pod.get("spec") or {}).get("containers") or []:
        if container.get("name") != CHUTE_CONTAINER:
            continue
        entries = [e for e in container.get("env") or [] if e.get("name") == GPU_ENV]
        if len(entries) != 1 or "valueFrom" in entries[0]:
            return False
        return bool(_gpu_list(CHUTE_CONTAINER, entries[0].get("value") or ""))
    return True


def _gpu_list(container: Optional[str], value: str) -> Set[str]:
    if value.strip().lower() in NO_GPUS:
        return set()
    gpus = set()
    for item in value.split(","):
        item = item.strip()
        normal = "GPU-" + item[4:].lower() if item[:4].upper() == "GPU-" else item
        if not _GPU_UUID.fullmatch(normal):
            raise GpuRequestError(
                f"container '{container}' {GPU_ENV} names {item!r}; only GPU UUIDs "
                "(GPU-xxxxxxxx-...) can be checked for exclusive use"
            )
        gpus.add(normal)
    return gpus


class GpuExclusivityValidator(ValidatorBase):
    """Refuse a chute Pod naming a GPU a running chutes container holds."""

    async def validate(self, admission_review: Dict) -> ValidationResult:
        request = admission_review.get("request") or {}
        if (
            request.get("namespace") != CHUTES_NAMESPACE
            or (request.get("kind") or {}).get("kind") != "Pod"
            or request.get("operation") != "CREATE"
        ):
            return ValidationResult.allow()

        pod = request.get("object") or {}
        try:
            wanted = requested_gpus(pod)
            names_gpus = chute_container_names_gpus(pod)
        except GpuRequestError as e:
            return ValidationResult.deny(f"Chutes namespace: {e}")
        if not names_gpus:
            return ValidationResult.deny(
                f"Chutes namespace: container '{CHUTE_CONTAINER}' must set {GPU_ENV} to the "
                "GPU UUIDs it uses"
            )
        if not wanted:
            return ValidationResult.allow()

        try:
            gpu_uuids = _driver_gpus()
            unknown = sorted(wanted - set(gpu_uuids.values()))
            if unknown:
                return ValidationResult.deny(
                    f"Chutes namespace: GPUs {', '.join(unknown)} are not on this node"
                )
            held = await self._held(gpu_uuids)
        except GpuCheckError as e:
            logger.error("GPU exclusivity check failed: %s", e)
            return ValidationResult.deny(
                f"Chutes namespace: could not check which GPUs are in use ({e}); "
                "the Job retries this pod automatically"
            )
        holders = sorted({holder for gpu in wanted for holder in held.get(gpu, ())})
        if not holders:
            return ValidationResult.allow()
        shared = sorted(wanted & held.keys())
        logger.warning("Refused a pod: GPUs %s held by %s", shared, holders)
        return ValidationResult.deny(
            f"Chutes namespace: GPUs {', '.join(shared)} are still in use by "
            f"{'; '.join(holders)}. A deleted pod's container keeps its GPUs until it has "
            "exited, even after a force delete. This pod is refused until then; the Job "
            "retries it automatically (at most every 60 seconds), so wait for the old chute "
            "to finish shutting down."
        )

    async def _held(self, gpu_uuids: Dict[int, str]) -> Dict[str, Set[str]]:
        """GPU UUID -> the running chutes containers that hold it."""
        try:
            state = await read_runtime_state(
                self.config.cri_list_socket, self.config.gpu_check_timeout
            )
            pod_names = {
                container["id"]: (container.get("labels") or {}).get(_POD_NAME_LABEL)
                for container in state["containers"]["containers"]
            }
            held: Dict[str, Set[str]] = {}
            for record in state["container_devices"]:
                container_id = record["id"]
                pod = pod_names.get(container_id)
                holder = f"running container {container_id[:12]}" + (
                    f" of pod {pod}" if pod else ""
                )
                for gpu in held_gpus(record, gpu_uuids):
                    held.setdefault(gpu, set()).add(holder)
            return held
        except (WorkloadRuntimeError, KeyError, TypeError, AttributeError) as e:
            raise GpuCheckError(f"unreadable container runtime: {e!r}") from e


def _driver_gpus() -> Dict[int, str]:
    """The driver's GPUs, UUIDs lowercased as requested_gpus normalises them."""
    try:
        return {
            minor: "GPU-" + uuid[4:].lower()
            for minor, uuid in gpu_uuids_by_device_number().items()
        }
    except (OSError, KeyError, ValueError) as e:
        raise GpuCheckError(f"unreadable driver GPU list: {e!r}") from e
