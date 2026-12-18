"""GPU exclusivity at chute Pod CREATE: a new chute Pod is refused while a running chutes container
holds a GPU it names."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sek8s.config import AdmissionConfig
from sek8s.exceptions import WorkloadRuntimeError
from sek8s.services.admission_controller import AdmissionController
from sek8s.validators import gpu_exclusivity
from sek8s.validators.gpu_exclusivity import GpuExclusivityValidator, requested_gpus

GPU_A = "GPU-9a05b8d3-735d-0957-5901-058b7f743a6b"
GPU_B = "GPU-2633c6f1-0e44-61f8-1f1c-3c3a8d1f4b20"
GPU_C = "GPU-d52bd152-0847-8ba8-ca49-e07ec1f002e6"
DRIVER = {3: GPU_A, 4: GPU_B, 5: GPU_C}
OLD = "d" * 64


def _pod(gpus, init_gpus="void"):
    return {
        "metadata": {"generateName": "chute-b-"},
        "spec": {
            "initContainers": [
                {
                    "name": "cache-init",
                    "env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": init_gpus}],
                }
            ],
            "containers": [
                {
                    "name": "chute",
                    "env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": gpus}],
                }
            ],
        },
    }


def _review(pod, namespace="chutes", kind="Pod", operation="CREATE"):
    return {
        "request": {
            "uid": "uid-1",
            "namespace": namespace,
            "kind": {"kind": kind},
            "operation": operation,
            "object": pod,
        }
    }


def _record(container_id, minors):
    return {
        "id": container_id,
        "devices": [
            {"path": f"/dev/nvidia{m}", "type": "c", "major": 195, "minor": m}
            for m in minors
        ],
        "cgroup": [
            {"allow": True, "type": "c", "major": 195, "minor": m, "access": "rwm"}
            for m in minors
        ],
    }


def _container(container_id, pod_name):
    return {"id": container_id, "labels": {"io.kubernetes.pod.name": pod_name}}


@pytest.fixture
def runtime(monkeypatch):
    """The driver's GPUs and cri-list's running containers with their device records."""
    state = SimpleNamespace(containers=[], records=[])
    monkeypatch.setattr(
        gpu_exclusivity, "gpu_uuids_by_device_number", lambda: dict(DRIVER)
    )

    async def _read(socket_path, timeout):
        assert socket_path == "/run/cri-list/list.sock"
        return {
            "containers": {"containers": state.containers},
            "container_devices": state.records,
        }

    state.read = AsyncMock(side_effect=_read)
    monkeypatch.setattr(gpu_exclusivity, "read_runtime_state", state.read)
    return state


@pytest.fixture
def validator():
    return GpuExclusivityValidator(AdmissionConfig())


async def _decide(validator, pod):
    return await validator.validate(_review(pod))


def test_the_admission_controller_runs_the_check():
    controller = AdmissionController(AdmissionConfig())

    assert any(isinstance(v, GpuExclusivityValidator) for v in controller.validators)


# --- what a Pod names -----------------------------------------------------------------------


def test_requested_gpus_are_the_uuids_every_container_names():
    pod = _pod(f"{GPU_A}, {GPU_B.upper().replace('GPU-', 'gpu-')}", init_gpus="none")

    assert requested_gpus(pod) == {GPU_A, GPU_B}


@pytest.mark.parametrize("value", ["", "void", "none", "VOID"])
def test_values_that_give_no_gpus_name_none(value):
    assert requested_gpus(_pod(value, init_gpus=value)) == set()


@pytest.mark.parametrize(
    "value", ["all", "0", "0,1", "GPU-1", f"{GPU_A},all", "MIG-GPU-x/1/0", f"{GPU_A},"]
)
@pytest.mark.asyncio
async def test_a_pod_naming_gpus_other_than_by_uuid_is_refused(
    runtime, validator, value
):
    result = await _decide(validator, _pod(value))

    assert not result.allowed
    assert "only GPU UUIDs" in result.messages[0]


@pytest.mark.asyncio
async def test_a_pod_taking_its_gpus_from_a_reference_is_refused(runtime, validator):
    pod = _pod(GPU_A)
    pod["spec"]["containers"][0]["env"] = [
        {
            "name": "NVIDIA_VISIBLE_DEVICES",
            "valueFrom": {"fieldRef": {"fieldPath": "x"}},
        }
    ]

    result = await _decide(validator, pod)

    assert not result.allowed
    assert "from a reference" in result.messages[0]


# --- what it applies to ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "namespace, kind, operation",
    [
        ("gpu-operator", "Pod", "CREATE"),
        ("chutes", "Job", "CREATE"),
        ("chutes", "Pod", "UPDATE"),
    ],
)
async def test_only_chute_pod_creation_is_checked(
    runtime, validator, namespace, kind, operation
):
    runtime.records = [_record(OLD, [3])]

    result = await validator.validate(
        _review(_pod(GPU_A), namespace=namespace, kind=kind, operation=operation)
    )

    assert result.allowed
    runtime.read.assert_not_awaited()


@pytest.mark.parametrize("value", ["void", "none", ""])
@pytest.mark.asyncio
async def test_a_chute_container_naming_no_gpus_is_refused(runtime, validator, value):
    """The runtime would take its GPUs from the image's environment, which the check cannot see."""
    result = await _decide(validator, _pod(value))

    assert not result.allowed
    assert "must set NVIDIA_VISIBLE_DEVICES" in result.messages[0]
    runtime.read.assert_not_awaited()


@pytest.mark.parametrize(
    "env",
    [
        [],
        [
            {"name": "NVIDIA_VISIBLE_DEVICES", "value": GPU_A},
            {"name": "NVIDIA_VISIBLE_DEVICES", "value": GPU_B},
        ],
    ],
    ids=["unset", "set twice"],
)
@pytest.mark.asyncio
async def test_a_chute_container_without_one_gpu_list_is_refused(
    runtime, validator, env
):
    pod = _pod(GPU_A)
    pod["spec"]["containers"][0]["env"] = env

    assert not (await _decide(validator, pod)).allowed
    runtime.read.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_pod_without_a_chute_container_naming_no_gpus_is_admitted(
    runtime, validator
):
    pod = _pod("void")
    pod["spec"]["containers"][0]["name"] = "other"

    assert (await _decide(validator, pod)).allowed
    runtime.read.assert_not_awaited()


@pytest.mark.parametrize(
    "driver", [{}, {4: GPU_B}], ids=["empty driver list", "gpu not listed"]
)
@pytest.mark.asyncio
async def test_a_gpu_the_driver_does_not_list_is_refused(
    runtime, validator, monkeypatch, driver
):
    """An empty or partial driver list would otherwise find no holder and admit the pod."""
    monkeypatch.setattr(
        gpu_exclusivity, "gpu_uuids_by_device_number", lambda: dict(driver)
    )

    result = await _decide(validator, _pod(f"{GPU_A},{GPU_B}"))

    assert not result.allowed
    assert GPU_A in result.messages[0] and "are not on this node" in result.messages[0]
    runtime.read.assert_not_awaited()


@pytest.mark.asyncio
async def test_driver_uuids_are_compared_case_insensitively(
    runtime, validator, monkeypatch
):
    monkeypatch.setattr(
        gpu_exclusivity, "gpu_uuids_by_device_number", lambda: {3: GPU_A.upper()}
    )

    assert (await _decide(validator, _pod(GPU_A))).allowed


# --- what holds a GPU -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pod_on_free_gpus_is_admitted(runtime, validator):
    runtime.records = [_record(OLD, [3])]

    assert (await _decide(validator, _pod(f"{GPU_B},{GPU_C}"))).allowed


@pytest.mark.asyncio
async def test_a_running_container_holds_its_gpus_even_after_a_force_delete(
    runtime, validator
):
    # A force delete removes only the API object; the container runs on until it exits.
    runtime.containers = [_container(OLD, "chute-a-x1")]
    runtime.records = [_record(OLD, [3, 4])]

    result = await _decide(validator, _pod(f"{GPU_B},{GPU_C}"))

    assert not result.allowed
    message = result.messages[0]
    assert (
        f"GPUs {GPU_B} are still in use by running container {'d' * 12} of pod chute-a-x1"
        in message
    )
    assert GPU_A not in message and GPU_C not in message
    assert "even after a force delete" in message
    assert "retries it automatically" in message


@pytest.mark.asyncio
async def test_a_container_without_a_pod_name_is_named_by_its_id(runtime, validator):
    runtime.records = [_record(OLD, [3])]

    result = await _decide(validator, _pod(GPU_A))

    assert not result.allowed
    assert f"running container {'d' * 12}." in result.messages[0]


@pytest.mark.asyncio
async def test_every_holder_is_named(runtime, validator):
    runtime.containers = [
        _container(OLD, "chute-a-x1"),
        _container("e" * 64, "chute-c-y2"),
    ]
    runtime.records = [_record(OLD, [3]), _record("e" * 64, [4])]

    message = (await _decide(validator, _pod(f"{GPU_A},{GPU_B}"))).messages[0]

    assert "pod chute-a-x1" in message and "pod chute-c-y2" in message


@pytest.mark.asyncio
async def test_a_container_reaching_every_gpu_holds_them_all(runtime, validator):
    runtime.records = [
        {
            "id": "e" * 64,
            "devices": [],
            "cgroup": [{"allow": True, "type": "c", "access": "rwm"}],
        }
    ]

    assert not (await _decide(validator, _pod(GPU_C))).allowed


@pytest.mark.asyncio
async def test_a_gpu_is_free_again_once_its_container_exits(runtime, validator):
    runtime.records = [_record(OLD, [3])]
    assert not (await _decide(validator, _pod(GPU_A))).allowed

    runtime.records = []

    assert (await _decide(validator, _pod(GPU_A))).allowed


# --- when the GPUs in use cannot be read ----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        WorkloadRuntimeError("Timed out reading the container runtime"),
        {"containers": {"containers": []}},
        {"container_devices": []},
    ],
    ids=["unreadable", "no-device-records", "no-containers"],
)
async def test_an_unreadable_runtime_refuses_the_pod(runtime, validator, failure):
    if isinstance(failure, Exception):
        runtime.read.side_effect = failure
    else:
        runtime.read.side_effect = None
        runtime.read.return_value = failure

    result = await _decide(validator, _pod(GPU_A))

    assert not result.allowed
    assert "could not check which GPUs are in use" in result.messages[0]
    assert "unreadable container runtime" in result.messages[0]


@pytest.mark.asyncio
async def test_an_unreadable_driver_gpu_list_refuses_the_pod(
    runtime, validator, monkeypatch
):
    def _broken():
        raise OSError("no /proc/driver/nvidia")

    monkeypatch.setattr(gpu_exclusivity, "gpu_uuids_by_device_number", _broken)

    assert not (await _decide(validator, _pod(GPU_A))).allowed
