"""The GPUs a chute container was given, from the runtime and the driver.

The runtime records them twice: the device plugin's allocation, as CDI device names
(``k8s.device-plugin.nvidia.com/gpu=GPU-<uuid>``), and the ``/dev/nvidiaN`` device nodes placed
in the container's runtime spec. A GPU's node is the character device with major number 195 and
minor number N; the driver lists each GPU's minor number ("Device Minor") with its UUID in
``/proc/driver/nvidia/gpus/*/information``. The two records must name the same GPUs.
"""

import re
from pathlib import Path

from sek8s.exceptions import WorkloadDigestError

DRIVER_GPUS = Path("/proc/driver/nvidia/gpus")
NVIDIA_DEVICE_MAJOR = 195
CDI_GPU_PREFIX = "k8s.device-plugin.nvidia.com/gpu="
_GPU_NODE = re.compile(r"/dev/nvidia\d+")


def gpu_uuids_by_device_number() -> dict[int, str]:
    """N of /dev/nvidiaN -> GPU UUID, for every GPU the driver has."""
    uuids = {}
    for info in DRIVER_GPUS.glob("*/information"):
        fields = dict(
            line.split(":", 1) for line in info.read_text().splitlines() if ":" in line
        )
        uuids[int(fields["Device Minor"])] = fields["GPU UUID"].strip()
    return uuids


def container_gpu_uuids(container_id: str, container_devices: list[dict]) -> list[str]:
    """The UUIDs of the GPUs the container holds, sorted; refuse if the records disagree.

    ``container_devices`` are the running chutes containers' device nodes and CDI devices, as
    cri-list reports them.
    """
    matches = [c for c in container_devices if c.get("id") == container_id]
    if len(matches) != 1:
        raise WorkloadDigestError(f"No device record for container {container_id}")
    devices = matches[0]
    gpu_uuids = gpu_uuids_by_device_number()
    try:
        by_device_node = {
            gpu_uuids[node["minor"]]
            for node in devices.get("devices") or []
            if node.get("major") == NVIDIA_DEVICE_MAJOR
            and _GPU_NODE.fullmatch(node.get("path", ""))
        }
    except KeyError as e:
        raise WorkloadDigestError(
            f"GPU device node {e} is unknown to the driver"
        ) from e
    by_allocation = {
        name.removeprefix(CDI_GPU_PREFIX)
        for name in (d.get("name", "") for d in devices.get("cdi") or [])
        if name.startswith(CDI_GPU_PREFIX)
    }
    if by_device_node != by_allocation:
        raise WorkloadDigestError(
            "Container GPU devices do not match its allocation: "
            f"devices {sorted(by_device_node)}, allocated {sorted(by_allocation)}"
        )
    return sorted(by_device_node)
