"""A chute container's GPUs: its device nodes, mapped through the driver, must equal the GPUs the
device plugin allocated it (its CDI devices)."""

import pytest

from sek8s.exceptions import WorkloadDigestError
from sek8s.workload.gpus import container_gpu_uuids, gpu_uuids_by_device_number

GPU_A = "GPU-9a05b8d3-735d-0957-5901-058b7f743a6b"
GPU_B = "GPU-4485b1a7-5a1c-60f1-ecbe-b3e13e51a3e8"
CONTROL = [
    {"path": "/dev/nvidiactl", "major": 195, "minor": 255},
    {"path": "/dev/nvidia-modeset", "major": 195, "minor": 254},
    {"path": "/dev/nvidia-uvm", "major": 240, "minor": 0},
    {"path": "/dev/dri/card3", "major": 226, "minor": 3},
]


@pytest.fixture(autouse=True)
def driver(tmp_path, monkeypatch):
    """The driver's GPU table, /dev/nvidia3 and /dev/nvidia4, without /proc."""
    for bus, uuid, number in (("0000:a4:00.0", GPU_A, 3), ("0000:81:00.0", GPU_B, 4)):
        (tmp_path / bus).mkdir()
        (tmp_path / bus / "information").write_text(
            f"Model: \t\t NVIDIA H200\nIRQ:   \t\t 0\nGPU UUID: \t {uuid}\n"
            f"Video BIOS: \t ??.??.??.??.??\nBus Type: \t PCIe\nDevice Minor: \t {number}\n"
            f"Bus Location: \t {bus}\n"
        )
    monkeypatch.setattr("sek8s.workload.gpus.DRIVER_GPUS", tmp_path)


def _node(minor):
    return {"path": f"/dev/nvidia{minor}", "major": 195, "minor": minor}


def _cdi(uuid):
    return {"name": f"k8s.device-plugin.nvidia.com/gpu={uuid}"}


def _record(devices, cdi, container_id="ctr"):
    return {"id": container_id, "devices": devices, "cdi": cdi}


def test_gpus_are_the_nodes_the_container_holds_when_they_match_its_allocation():
    record = _record(CONTROL + [_node(4), _node(3)], [_cdi(GPU_B), _cdi(GPU_A)])

    assert container_gpu_uuids("ctr", [record]) == sorted([GPU_A, GPU_B])


def test_a_container_without_gpus_has_none():
    assert container_gpu_uuids("ctr", [_record(None, None)]) == []
    assert container_gpu_uuids("ctr", [_record(CONTROL, [])]) == []


@pytest.mark.parametrize(
    "devices, cdi",
    [
        ([_node(3), _node(4)], [_cdi(GPU_A)]),  # a node it was not allocated
        ([_node(3)], [_cdi(GPU_A), _cdi(GPU_B)]),  # an allocation it does not hold
        ([_node(3)], [_cdi(GPU_B)]),  # a different GPU
        ([_node(3)], [{"name": "k8s.device-plugin.nvidia.com/gpu=all"}]),
        ([], [_cdi(GPU_A)]),
    ],
    ids=["extra-node", "missing-node", "other-gpu", "all", "no-nodes"],
)
def test_nodes_that_disagree_with_the_allocation_are_refused(devices, cdi):
    with pytest.raises(WorkloadDigestError, match="do not match its allocation"):
        container_gpu_uuids("ctr", [_record(devices, cdi)])


def test_a_node_the_driver_does_not_know_is_refused():
    with pytest.raises(WorkloadDigestError, match="unknown to the driver"):
        container_gpu_uuids("ctr", [_record([_node(9)], [_cdi(GPU_A)])])


@pytest.mark.parametrize("records", [[], [_record(None, None, "other")]])
def test_a_container_without_a_device_record_is_refused(records):
    with pytest.raises(WorkloadDigestError, match="No device record"):
        container_gpu_uuids("ctr", records)


def test_driver_table_maps_each_device_number_to_its_uuid():
    assert gpu_uuids_by_device_number() == {3: GPU_A, 4: GPU_B}
