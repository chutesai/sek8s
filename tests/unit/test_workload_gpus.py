"""A chute container's GPUs: the GPUs its device cgroup lets it read or write, mapped through the
driver, which must be exactly its GPU device nodes; none, or a wildcard rule, is refused."""

import pytest

from sek8s.exceptions import WorkloadDigestError
from sek8s.workload.gpus import container_gpu_uuids, gpu_uuids_by_device_number

GPU_A = "GPU-9a05b8d3-735d-0957-5901-058b7f743a6b"
GPU_B = "GPU-4485b1a7-5a1c-60f1-ecbe-b3e13e51a3e8"
CONTROL = [
    {"path": "/dev/nvidiactl", "type": "c", "major": 195, "minor": 255},
    {"path": "/dev/nvidia-modeset", "type": "c", "major": 195, "minor": 254},
    {"path": "/dev/nvidia-uvm", "type": "c", "major": 240, "minor": 0},
    {"path": "/dev/dri/card3", "type": "c", "major": 226, "minor": 3},
]
DENY_ALL = {"allow": False, "access": "rwm"}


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
    return {"path": f"/dev/nvidia{minor}", "type": "c", "major": 195, "minor": minor}


def _allow(minor, major=195, kind="c", access="rwm"):
    return {
        "allow": True,
        "type": kind,
        "major": major,
        "minor": minor,
        "access": access,
    }


def _record(devices, cgroup, container_id="ctr"):
    return {"id": container_id, "devices": devices, "cgroup": cgroup}


# The runtime's control-device and default mknod rules, which grant no GPU.
CONTROL_RULES = [
    DENY_ALL,
    _allow(255),
    _allow(254),
    _allow(0, major=240),
    _allow(None, major=None, access="m"),
    _allow(None, major=None, kind="b", access="m"),
]


def test_gpus_are_the_ones_the_cgroup_allows_and_the_container_has_nodes_for():
    record = _record(
        CONTROL + [_node(4), _node(3)],
        CONTROL_RULES + [_allow(4), _allow(3, access="rw")],
    )

    assert container_gpu_uuids("ctr", [record]) == sorted([GPU_A, GPU_B])


@pytest.mark.parametrize(
    "devices, cgroup",
    [(None, None), (CONTROL, CONTROL_RULES)],
    ids=["no-record-fields", "control-devices-only"],
)
def test_a_container_without_gpus_is_refused(devices, cgroup):
    with pytest.raises(WorkloadDigestError, match="holds no GPUs"):
        container_gpu_uuids("ctr", [_record(devices, cgroup)])


@pytest.mark.parametrize(
    "devices, cgroup",
    [
        ([_node(3), _node(4)], [_allow(3)]),  # a node the cgroup does not allow
        ([_node(3)], [_allow(3), _allow(4)]),  # an allowed GPU it could mknod
        ([_node(3)], [_allow(4)]),  # a different GPU
        ([_node(3)], [_allow(3, access="m")]),  # mknod only
        ([_node(3)], [{**_allow(3), "allow": False}]),
        ([], [_allow(3)]),
    ],
    ids=["extra-node", "extra-rule", "other-gpu", "mknod-only", "denied", "no-nodes"],
)
def test_nodes_that_disagree_with_the_cgroup_are_refused(devices, cgroup):
    with pytest.raises(WorkloadDigestError, match="do not match its device cgroup"):
        container_gpu_uuids("ctr", [_record(devices, cgroup)])


@pytest.mark.parametrize(
    "rule",
    [
        {"allow": True, "access": "rwm"},  # privileged: no type, every device
        _allow(None, major=None, kind="a"),
        _allow(None, major=None),
        _allow(None, major=-1),
        _allow(None),
        _allow(-1),
    ],
    ids=[
        "privileged",
        "type-a",
        "any-char",
        "major-minus-1",
        "any-minor",
        "minor-minus-1",
    ],
)
def test_a_cgroup_rule_that_allows_every_gpu_is_refused(rule):
    with pytest.raises(WorkloadDigestError, match="allows every GPU"):
        container_gpu_uuids("ctr", [_record([_node(3)], [_allow(3), rule])])


def test_a_node_the_driver_does_not_know_is_refused():
    with pytest.raises(WorkloadDigestError, match="unknown to the driver"):
        container_gpu_uuids("ctr", [_record([_node(9)], [_allow(9)])])


@pytest.mark.parametrize("records", [[], [_record(None, None, "other")]])
def test_a_container_without_a_device_record_is_refused(records):
    with pytest.raises(WorkloadDigestError, match="No device record"):
        container_gpu_uuids("ctr", records)


def test_driver_table_maps_each_device_number_to_its_uuid():
    assert gpu_uuids_by_device_number() == {3: GPU_A, 4: GPU_B}
