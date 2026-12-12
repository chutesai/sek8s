"""The calling pod's containers, from the container runtime's view of the chute pods.

The runtime is read through the cri-list socket: each connection is answered with one
JSON document and takes no request, so this service asks the runtime nothing of its own. The
document holds the ready pod sandboxes of the chutes namespace (`crictl inspectp`, which
carries each pod's IP), the running containers (`crictl ps`), the images
(`crictl images`) and each running chutes container's device nodes and device cgroup rules
from its OCI bundle (`container_devices`).

A pod is found by the IP its request arrived from, and must carry the chute workload label.
"""

import asyncio
import ipaddress
import json
from typing import Any

from sek8s.exceptions import WorkloadDigestError, WorkloadRuntimeError
from sek8s.workload.digest import chute_container, chute_image_digest
from sek8s.workload.gpus import container_gpu_uuids

# Well above a full node's worth of pods and containers.
MAX_STATE_BYTES = 8 * 1024 * 1024

# The label the admission policy requires on every chute workload.
CHUTE_LABEL = ("chutes/chute", "true")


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
        raise WorkloadRuntimeError("Container runtime data is not JSON") from e
    if not isinstance(state, dict):
        raise WorkloadRuntimeError("Container runtime data is not an object")
    return state


def _address(value: Any) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def pod_containers(state: dict, pod_ip: str) -> list[dict]:
    """The runtime's container entries for the one ready chute pod that holds ``pod_ip``."""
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
        return [
            container
            for container in state["containers"]["containers"]
            if container["podSandboxId"] == sandboxes[0]["id"]
        ]
    except (KeyError, TypeError) as e:
        raise WorkloadRuntimeError(f"Unexpected container runtime data: {e!r}") from e


async def caller_workload(
    pod_ip: str, socket_path: str, timeout: float
) -> tuple[str, list[str]]:
    """The image digest and the GPU UUIDs of the chute container of the pod at ``pod_ip``."""
    state = await read_runtime_state(socket_path, timeout)
    containers = pod_containers(state, pod_ip)
    try:
        images = state["images"]["images"]
    except (KeyError, TypeError) as e:
        raise WorkloadRuntimeError(f"Unexpected container runtime data: {e!r}") from e
    digest = chute_image_digest(containers, images)
    try:
        gpu_uuids = container_gpu_uuids(
            chute_container(containers)["id"], state["container_devices"]
        )
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as e:
        raise WorkloadRuntimeError(f"Unreadable GPU assignment: {e!r}") from e
    return digest, gpu_uuids
