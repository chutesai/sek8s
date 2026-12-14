"""The GPUs a chute container was given, from its OCI bundle and the driver.

The bundle's spec is the one runc created the container from, after the NVIDIA runtime added the
GPUs (from ``NVIDIA_VISIBLE_DEVICES`` or a CDI allocation). A GPU is the character device with
major number 195 and minor number N, ``/dev/nvidiaN``; the driver lists each GPU's minor number
("Device Minor") with its UUID in ``/proc/driver/nvidia/gpus/*/information``. The container holds
the GPUs its device cgroup lets it read or write, and must have exactly those GPU nodes.
"""

import re
from pathlib import Path

from sek8s.exceptions import WorkloadDigestError

DRIVER_GPUS = Path("/proc/driver/nvidia/gpus")
NVIDIA_DEVICE_MAJOR = 195
_GPU_NODE = re.compile(r"/dev/nvidia\d+")
_ANY = (None, -1)


def gpu_uuids_by_device_number() -> dict[int, str]:
    """N of /dev/nvidiaN -> GPU UUID, for every GPU the driver has."""
    uuids = {}
    for info in DRIVER_GPUS.glob("*/information"):
        fields = dict(
            line.split(":", 1) for line in info.read_text().splitlines() if ":" in line
        )
        uuids[int(fields["Device Minor"])] = fields["GPU UUID"].strip()
    return uuids


def _cgroup_gpus(rules: list[dict], gpu_uuids: dict[int, str]) -> set[str]:
    """The GPUs the device cgroup lets the container read or write; refuse a wildcard."""
    allowed = set()
    for rule in rules:
        if not rule.get("allow") or not {"r", "w"} & set(rule.get("access") or ""):
            continue
        kind, major, minor = rule.get("type"), rule.get("major"), rule.get("minor")
        if kind == "b" or (
            kind == "c" and major not in _ANY and major != NVIDIA_DEVICE_MAJOR
        ):
            continue
        if kind != "c" or major in _ANY or minor in _ANY:
            raise WorkloadDigestError(f"Device cgroup allows every GPU: {rule}")
        if minor in gpu_uuids:
            allowed.add(gpu_uuids[minor])
    return allowed


def _held_gpus(record: dict, gpu_uuids: dict[int, str]) -> set[str]:
    """Every GPU a container record could reach: its GPU nodes and its device cgroup's GPUs,
    every GPU for a wildcard rule or a node the driver does not know."""
    try:
        held = {
            gpu_uuids[node["minor"]]
            for node in record.get("devices") or []
            if node.get("major") == NVIDIA_DEVICE_MAJOR
            and _GPU_NODE.fullmatch(node.get("path", ""))
        }
        return held | _cgroup_gpus(record.get("cgroup") or [], gpu_uuids)
    except (KeyError, WorkloadDigestError):
        return set(gpu_uuids.values())


def require_exclusive_gpus(
    container_id: str, gpus: list[str], container_devices: list[dict]
) -> None:
    """Refuse when another running chutes container can reach any of these GPUs.

    The runtime gives a container whatever GPUs its environment names, whether or not another
    container holds them, so two chute pods can share one; neither is attested while they do.
    """
    gpu_uuids = gpu_uuids_by_device_number()
    for record in container_devices:
        if record.get("id") == container_id:
            continue
        shared = set(gpus) & _held_gpus(record, gpu_uuids)
        if shared:
            raise WorkloadDigestError(
                f"GPUs {sorted(shared)} are also held by container {record.get('id')}"
            )


def container_gpu_uuids(container_id: str, container_devices: list[dict]) -> list[str]:
    """The UUIDs of the GPUs the container holds, sorted; refuse none, or records that disagree.

    ``container_devices`` are the running chutes containers' device nodes and device cgroup
    rules, as cri-list reports them.
    """
    matches = [c for c in container_devices if c.get("id") == container_id]
    if len(matches) != 1:
        raise WorkloadDigestError(f"No device record for container {container_id}")
    record = matches[0]
    gpu_uuids = gpu_uuids_by_device_number()
    try:
        by_node = {
            gpu_uuids[node["minor"]]
            for node in record.get("devices") or []
            if node.get("major") == NVIDIA_DEVICE_MAJOR
            and _GPU_NODE.fullmatch(node.get("path", ""))
        }
    except KeyError as e:
        raise WorkloadDigestError(
            f"GPU device node {e} is unknown to the driver"
        ) from e
    by_cgroup = _cgroup_gpus(record.get("cgroup") or [], gpu_uuids)
    if by_node != by_cgroup:
        raise WorkloadDigestError(
            "Container GPU devices do not match its device cgroup: "
            f"devices {sorted(by_node)}, cgroup {sorted(by_cgroup)}"
        )
    if not by_node:
        raise WorkloadDigestError(f"Container {container_id} holds no GPUs")
    return sorted(by_node)
