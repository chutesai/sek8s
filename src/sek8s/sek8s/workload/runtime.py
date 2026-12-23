"""The calling pod's containers, from the container runtime's view of the chute pods.

The runtime is read through the cri-list socket: each connection is answered with one
JSON document and takes no request, so this service asks the runtime nothing of its own. The
document holds the ready pod sandboxes of the chutes namespace (`crictl inspectp`, which
carries each pod's IP), the running containers (`crictl ps`), the images
(`crictl images`) and each running chutes container's device nodes and device cgroup rules
from its OCI bundle (`container_devices`).

A pod is found by the IP its request arrived from, and must carry the chute workload label. Its
chute and launch config are its sandbox's chutes/chute-id and chutes/config-id labels, which the
admission policy pins to the pod's launch token when the pod is created and keeps from changing.
"""

import asyncio
import ipaddress
import json
from dataclasses import dataclass
from typing import Any

from sek8s.exceptions import WorkloadDigestError, WorkloadRuntimeError
from sek8s.workload.digest import chute_container, chute_image_digest
from sek8s.workload.gpus import container_gpu_uuids, require_exclusive_gpus

# Well above a full node's worth of pods and containers.
MAX_STATE_BYTES = 8 * 1024 * 1024

# The label the admission policy requires on every chute workload.
CHUTE_LABEL = ("chutes/chute", "true")

# The labels the admission policy pins to the chute and config of the pod's launch token.
CHUTE_ID_LABEL = "chutes/chute-id"
CONFIG_ID_LABEL = "chutes/config-id"


@dataclass(frozen=True)
class CallerWorkload:
    """The chute pod a request came from, as the runtime and its admitted labels describe it."""

    image_digest: str
    chute_id: str
    config_id: str
    gpus: list[str]


async def read_runtime_state(socket_path: str, timeout: float) -> dict:
    """The runtime's current pods and containers, read to end of stream."""

    async def _read() -> bytes:
        reader, writer = await asyncio.open_unix_connection(socket_path)
        try:
            chunks, size = [], 0
            while size <= MAX_STATE_BYTES:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            return b"".join(chunks)
        finally:
            writer.close()

    try:
        raw = await asyncio.wait_for(_read(), timeout=timeout)
    except asyncio.TimeoutError as e:
        raise WorkloadRuntimeError("Timed out reading the container runtime") from e
    except OSError as e:
        raise WorkloadRuntimeError(f"Could not read the container runtime: {e}") from e

    if len(raw) > MAX_STATE_BYTES:
        raise WorkloadRuntimeError("Container runtime data is larger than expected")
    try:
        state = json.loads(raw)
    except ValueError as e:
        # Empty means the helper failed before writing (its reason is in the cri-list log);
        # anything else is text mixed into its output, so show how it starts.
        start = f", starts {raw[:40].decode(errors='replace')!r}" if raw else ""
        raise WorkloadRuntimeError(
            f"Container runtime data is not JSON ({len(raw)} bytes{start})"
        ) from e
    if not isinstance(state, dict):
        raise WorkloadRuntimeError("Container runtime data is not an object")
    return state


def _address(value: Any) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def pod_containers(state: dict, pod_ip: str) -> tuple[dict, list[dict]]:
    """The sandbox of the one ready chute pod that holds ``pod_ip``, and its containers."""
    address = _address(pod_ip)
    if address is None:
        raise WorkloadDigestError(f"Not a pod address: {pod_ip!r}")

    try:
        sandboxes = [
            pod["status"]
            for pod in state["pods"]
            if _address(pod["status"]["network"]["ip"]) == address
        ]
        if len(sandboxes) != 1:
            raise WorkloadDigestError(
                f"Expected one ready chute pod at {address}, found {len(sandboxes)}"
            )
        key, value = CHUTE_LABEL
        if (sandboxes[0].get("labels") or {}).get(key) != value:
            raise WorkloadDigestError(f"Pod at {address} is not a chute workload")
        return sandboxes[0], [
            container
            for container in state["containers"]["containers"]
            if container["podSandboxId"] == sandboxes[0]["id"]
        ]
    except (KeyError, TypeError) as e:
        raise WorkloadRuntimeError(f"Unexpected container runtime data: {e!r}") from e


def _identity_label(sandbox: dict, key: str) -> str:
    value = (sandbox.get("labels") or {}).get(key)
    if not isinstance(value, str) or not value:
        raise WorkloadDigestError(f"Chute pod has no {key} label")
    return value


async def caller_workload(
    pod_ip: str, socket_path: str, timeout: float
) -> CallerWorkload:
    """The chute pod at ``pod_ip``: its image digest, chute, launch config and GPUs. Refused
    while another running chute container can reach any of its GPUs."""
    state = await read_runtime_state(socket_path, timeout)
    sandbox, containers = pod_containers(state, pod_ip)
    chute_id = _identity_label(sandbox, CHUTE_ID_LABEL)
    config_id = _identity_label(sandbox, CONFIG_ID_LABEL)
    try:
        images = state["images"]["images"]
    except (KeyError, TypeError) as e:
        raise WorkloadRuntimeError(f"Unexpected container runtime data: {e!r}") from e
    digest = chute_image_digest(containers, images)
    try:
        container_id = chute_container(containers)["id"]
        gpu_uuids = container_gpu_uuids(container_id, state["container_devices"])
        require_exclusive_gpus(container_id, gpu_uuids, state["container_devices"])
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as e:
        raise WorkloadRuntimeError(f"Unreadable GPU assignment: {e!r}") from e
    return CallerWorkload(digest, chute_id, config_id, gpu_uuids)
