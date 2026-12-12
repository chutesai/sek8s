"""The calling pod's containers, found by address in the runtime's pods and containers.

The runtime state is read from a real unix socket that answers each connection with one JSON
document, the way the cri-list socket does.
"""

import asyncio
import json

import pytest
import pytest_asyncio

from sek8s.exceptions import WorkloadDigestError, WorkloadRuntimeError
from sek8s.workload.runtime import (
    MAX_STATE_BYTES,
    caller_workload,
    pod_containers,
    read_runtime_state,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
POD_A, POD_B = "a" * 64, "b" * 64


CHUTE_LABELS = {"chutes/chute": "true", "chutes/config-id": "cfg-1"}


def _pod(sandbox_id, ip, labels=CHUTE_LABELS):
    return {
        "status": {
            "id": sandbox_id,
            "metadata": {"name": "pod-name-1", "namespace": "chutes"},
            "network": {"additionalIps": [], "ip": ip},
            "state": "SANDBOX_READY",
            "labels": labels,
        }
    }


IMAGE_IDS = {DIGEST_A: "sha256:" + "1" * 64, DIGEST_B: "sha256:" + "2" * 64}


def _container(sandbox_id, name="chute", digest=DIGEST_A):
    return {
        "id": "c" + sandbox_id[1:],
        "podSandboxId": sandbox_id,
        "metadata": {"name": name, "attempt": 0},
        "image": {
            "image": IMAGE_IDS[digest],
            "userSpecifiedImage": f"registry.example/owner-name/{name}@{digest}",
        },
        "imageRef": IMAGE_IDS[digest],
        "state": "CONTAINER_RUNNING",
    }


def _gpu_record(container_id):
    """A container holding /dev/nvidia3."""
    return {
        "id": container_id,
        "devices": [{"path": "/dev/nvidia3", "type": "c", "major": 195, "minor": 3}],
        "cgroup": [
            {"allow": False, "access": "rwm"},
            {"allow": True, "type": "c", "major": 195, "minor": 3, "access": "rwm"},
        ],
    }


def _state(pods, containers, container_devices=None):
    return {
        "pods": pods,
        "containers": {"containers": containers},
        "container_devices": (
            [_gpu_record(c["id"]) for c in containers]
            if container_devices is None
            else container_devices
        ),
        "images": {
            "images": [
                {"id": image_id, "repoDigests": [f"registry.example/name@{digest}"]}
                for digest, image_id in IMAGE_IDS.items()
            ]
        },
    }


STATE = _state(
    [_pod(POD_A, "10.42.0.20"), _pod(POD_B, "10.42.0.21")],
    [
        _container(POD_A, digest=DIGEST_A),
        _container(POD_B, digest=DIGEST_B),
    ],
)


GPU_UUID = "GPU-9a05b8d3-735d-0957-5901-058b7f743a6b"


@pytest.fixture(autouse=True)
def driver_gpus(monkeypatch):
    """The driver's GPU table, without /proc."""
    monkeypatch.setattr(
        "sek8s.workload.gpus.gpu_uuids_by_device_number", lambda: {3: GPU_UUID}
    )


@pytest_asyncio.fixture
async def runtime_socket(tmp_path):
    """A socket that answers each connection with `payload` and closes."""
    path = str(tmp_path / "runtime.sock")
    served = {"payload": json.dumps(STATE).encode(), "delay": 0.0}

    async def handle(reader, writer):
        await asyncio.sleep(served["delay"])
        writer.write(served["payload"])
        try:
            await writer.drain()
        except ConnectionError:
            pass  # the reader stops at its size limit
        writer.close()

    server = await asyncio.start_unix_server(handle, path=path)
    served["path"] = path
    yield served
    server.close()
    await server.wait_closed()


def test_containers_are_those_of_the_pod_at_the_address():
    state = _state(
        [_pod(POD_A, "10.42.0.20"), _pod(POD_B, "10.42.0.21")],
        [_container(POD_A), _container(POD_B), _container(POD_B, name="other")],
    )

    containers = pod_containers(state, "10.42.0.21")

    assert [c["metadata"]["name"] for c in containers] == ["chute", "other"]
    assert {c["podSandboxId"] for c in containers} == {POD_B}


@pytest.mark.parametrize(
    "labels",
    [{}, None, {"chutes/config-id": "cfg-1"}, {"chutes/chute": "false"}],
    ids=["empty", "absent", "no-chute-label", "other-value"],
)
def test_pod_without_the_chute_label_is_refused(labels):
    state = _state([_pod(POD_A, "10.42.0.20", labels)], [_container(POD_A)])

    with pytest.raises(WorkloadDigestError, match="not a chute workload"):
        pod_containers(state, "10.42.0.20")


def test_address_is_compared_as_an_address_not_as_text():
    state = _state([_pod(POD_A, "fd00::0a")], [_container(POD_A)])

    assert len(pod_containers(state, "fd00:0:0:0:0:0:0:a")) == 1


@pytest.mark.parametrize("pod_ip", ["", "not-an-address", "10.42.0.20, 10.42.0.21"])
def test_value_that_is_not_an_address_is_refused(pod_ip):
    with pytest.raises(WorkloadDigestError, match="Not a pod address"):
        pod_containers(STATE, pod_ip)


def test_address_of_no_ready_chute_pod_is_refused():
    with pytest.raises(WorkloadDigestError, match="found 0"):
        pod_containers(STATE, "10.42.0.99")


def test_address_held_by_two_pods_is_refused():
    state = _state([_pod(POD_A, "10.42.0.20"), _pod(POD_B, "10.42.0.20")], [])

    with pytest.raises(WorkloadDigestError, match="found 2"):
        pod_containers(state, "10.42.0.20")


def test_pod_without_an_address_matches_nothing():
    state = _state([_pod(POD_A, "")], [_container(POD_A)])

    with pytest.raises(WorkloadDigestError, match="found 0"):
        pod_containers(state, "10.42.0.20")


@pytest.mark.parametrize(
    "state",
    [
        {},
        {"pods": [{}], "containers": {"containers": []}},
        {"pods": [_pod(POD_A, "10.42.0.20")]},
        {"pods": [_pod(POD_A, "10.42.0.20")], "containers": {"containers": [{}]}},
        {"pods": None, "containers": {"containers": []}},
    ],
)
def test_unexpected_runtime_data_is_reported(state):
    with pytest.raises(WorkloadRuntimeError, match="Unexpected container runtime"):
        pod_containers(state, "10.42.0.20")


@pytest.mark.asyncio
async def test_runtime_state_is_read_from_the_socket(runtime_socket):
    assert await read_runtime_state(runtime_socket["path"], 5.0) == STATE


@pytest.mark.asyncio
async def test_caller_digest_is_the_chute_digest_of_the_pod_at_the_address(
    runtime_socket,
):
    path = runtime_socket["path"]

    assert await caller_workload("10.42.0.20", path, 5.0) == (DIGEST_A, [GPU_UUID])
    assert await caller_workload("10.42.0.21", path, 5.0) == (DIGEST_B, [GPU_UUID])


@pytest.mark.asyncio
async def test_caller_whose_chute_container_holds_no_gpus_is_refused(runtime_socket):
    container = _container(POD_A)
    record = {"id": container["id"], "devices": [], "cgroup": []}
    state = _state([_pod(POD_A, "10.42.0.20")], [container], [record])
    runtime_socket["payload"] = json.dumps(state).encode()

    with pytest.raises(WorkloadDigestError, match="holds no GPUs"):
        await caller_workload("10.42.0.20", runtime_socket["path"], 5.0)


@pytest.mark.asyncio
async def test_runtime_state_without_container_devices_is_reported(runtime_socket):
    state = dict(STATE)
    del state["container_devices"]
    runtime_socket["payload"] = json.dumps(state).encode()

    with pytest.raises(WorkloadRuntimeError, match="GPU assignment"):
        await caller_workload("10.42.0.20", runtime_socket["path"], 5.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "container_devices", [["not-a-record"], [{"id": "x", "devices": ["not-a-node"]}]]
)
async def test_malformed_container_devices_are_reported(
    runtime_socket, container_devices
):
    container = _container(POD_A)
    if container_devices[0] != "not-a-record":
        container_devices = [{**container_devices[0], "id": container["id"]}]
    state = _state([_pod(POD_A, "10.42.0.20")], [container], container_devices)
    runtime_socket["payload"] = json.dumps(state).encode()

    with pytest.raises(WorkloadRuntimeError, match="GPU assignment"):
        await caller_workload("10.42.0.20", runtime_socket["path"], 5.0)


@pytest.mark.asyncio
async def test_caller_digest_is_refused_for_a_pod_running_another_container(
    runtime_socket,
):
    state = _state(
        [_pod(POD_A, "10.42.0.20")],
        [_container(POD_A), _container(POD_A, name="sidecar", digest=DIGEST_B)],
    )
    runtime_socket["payload"] = json.dumps(state).encode()

    with pytest.raises(WorkloadDigestError, match="other than 'chute': sidecar"):
        await caller_workload("10.42.0.20", runtime_socket["path"], 5.0)


@pytest.mark.asyncio
async def test_absent_socket_is_reported(tmp_path):
    with pytest.raises(WorkloadRuntimeError, match="Could not read"):
        await read_runtime_state(str(tmp_path / "absent.sock"), 5.0)


@pytest.mark.asyncio
async def test_slow_runtime_times_out(runtime_socket):
    runtime_socket["delay"] = 1.0

    with pytest.raises(WorkloadRuntimeError, match="Timed out"):
        await read_runtime_state(runtime_socket["path"], 0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload, message",
    [
        (b"", "not JSON"),
        (b"usage: crictl", "not JSON"),
        (b"[]", "not an object"),
        (b" " * (MAX_STATE_BYTES + 1), "larger than expected"),
    ],
    ids=["empty", "text", "array", "oversize"],
)
async def test_unusable_runtime_data_is_reported(runtime_socket, payload, message):
    runtime_socket["payload"] = payload

    with pytest.raises(WorkloadRuntimeError, match=message):
        await read_runtime_state(runtime_socket["path"], 5.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("images", [None, {}, {"images": None}], ids=str)
async def test_runtime_state_without_an_image_list_is_reported(runtime_socket, images):
    state = dict(STATE)
    if images is None:
        del state["images"]
    else:
        state["images"] = images
    runtime_socket["payload"] = json.dumps(state).encode()

    with pytest.raises((WorkloadRuntimeError, WorkloadDigestError)):
        await caller_workload("10.42.0.20", runtime_socket["path"], 5.0)
