import hashlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from sek8s.config import AttestationServiceConfig
from sek8s.exceptions import WorkloadDigestError, WorkloadRuntimeError
from sek8s.models import DeviceInfo
from sek8s.providers.gpu import sanitize_gpu_id
from sek8s.providers.nvtrust import NvEvidence
from sek8s.services.attestation import AttestationServer
from sek8s.workload.runtime import CallerWorkload

GPU_EVIDENCE = '[{"evidence": "ok"}]'
SWITCH_EVIDENCE = '[{"evidence": "switch"}]'
POD_GPUS = ["GPU-9a05b8d3-735d-0957-5901-058b7f743a6b"]


def _sha(text):
    return hashlib.sha256(text.encode()).digest()


def _bound(nonce, workload=None, gpu=GPU_EVIDENCE, switch=SWITCH_EVIDENCE):
    """sha256(nonce ‖ [digest ‖ sha256(chute_id) ‖ sha256(config_id) ‖] sha256(gpu) ‖
    sha256(switch)), recomputed independently."""
    data = bytes.fromhex(nonce)
    if workload:
        data += bytes.fromhex(workload["image_digest"].removeprefix("sha256:"))
        data += _sha(workload["chute_id"]) + _sha(workload["config_id"])
    data += (
        hashlib.sha256(gpu.encode()).digest() + hashlib.sha256(switch.encode()).digest()
    )
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def sample_devices():
    return [
        DeviceInfo(
            uuid="d52bd15208478ba8ca49e07ec1f002e6",
            name="NVIDIA H200",
            memory=150_754_820_096,
            major=9,
            minor=0,
            clock_rate=1_980_000.0,
            ecc=True,
            model_short_ref="h200",
        ),
        DeviceInfo(
            uuid="d1cddac2cd1195eedcfe291ce243bf32",
            name="NVIDIA H200",
            memory=150_754_820_096,
            major=9,
            minor=0,
            clock_rate=1_980_000.0,
            ecc=True,
            model_short_ref="h200",
        ),
    ]


@pytest.fixture
def attestation_client(monkeypatch, sample_devices):
    class FakeGpuDeviceProvider:
        def __init__(self, devices):
            self.devices = devices
            self.calls = []

        def get_device_info(self, gpu_ids):
            self.calls.append(gpu_ids)
            if not gpu_ids:
                return self.devices

            formatted = [sanitize_gpu_id(gpu_id) for gpu_id in gpu_ids]
            return [device for device in self.devices if device.uuid in formatted]

    provider = FakeGpuDeviceProvider(sample_devices)

    tdx_provider = MagicMock()
    tdx_provider.get_quote = AsyncMock(return_value=b"fake-quote")

    nvtrust_provider = MagicMock()
    nvtrust_provider.__enter__.return_value = nvtrust_provider
    nvtrust_provider.__exit__.return_value = False
    nvtrust_provider.get_evidence = AsyncMock(
        return_value=NvEvidence(gpu=GPU_EVIDENCE, nvswitch=SWITCH_EVIDENCE)
    )

    monkeypatch.setattr(
        "sek8s.services.attestation.GpuDeviceProvider",
        lambda: provider,
    )
    # The service resolves its provider at request time via QuoteProvider.create(), so the
    # TEE is chosen by the guest it is running in rather than fixed at import.
    monkeypatch.setattr(
        "sek8s.services.attestation.QuoteProvider.create",
        staticmethod(lambda tee_type=None: tdx_provider),
    )
    monkeypatch.setattr(
        "sek8s.services.attestation.NvEvidenceProvider",
        lambda timeout: nvtrust_provider,
    )

    config = AttestationServiceConfig(
        hostname="test-node",
        tls_cert_path=None,
        tls_key_path=None,
        client_ca_path=None,
    )
    server = AttestationServer(config)
    client = TestClient(server.app)
    client.gpu_provider = provider
    client.tdx_provider = tdx_provider
    client.nvtrust_provider = nvtrust_provider
    return client


def test_get_devices_with_repeated_query_params(attestation_client):
    response = attestation_client.get(
        "/devices",
        params=[
            ("gpu_ids", "GPU-d52bd152-0847-8ba8-ca49-e07ec1f002e6"),
            ("gpu_ids", "GPU-d1cddac2-cd11-95ee-dcfe-291ce243bf32"),
        ],
    )

    assert response.status_code == 200
    payload = response.json()
    assert {device["uuid"] for device in payload} == {
        "d52bd15208478ba8ca49e07ec1f002e6",
        "d1cddac2cd1195eedcfe291ce243bf32",
    }


def test_get_devices_with_comma_separated_gpu_ids(attestation_client):
    response = attestation_client.get(
        "/devices",
        params={
            "gpu_ids": ",".join(
                [
                    "GPU-d52bd152-0847-8ba8-ca49-e07ec1f002e6",
                    "GPU-d1cddac2-cd11-95ee-dcfe-291ce243bf32",
                ]
            )
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert {device["uuid"] for device in payload} == {
        "d52bd15208478ba8ca49e07ec1f002e6",
        "d1cddac2cd1195eedcfe291ce243bf32",
    }


def test_attest_with_comma_separated_gpu_ids(attestation_client):
    nonce = "a" * 64
    response = attestation_client.get(
        "/attest",
        params={
            "nonce": nonce,
            "gpu_ids": "GPU-1,GPU-2",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["quote"] == "ZmFrZS1xdW90ZQ=="  # base64 of fake quote
    assert "tdx_quote" not in data
    assert data["gpu_evidence"] == GPU_EVIDENCE
    assert data["nvswitch_evidence"] == SWITCH_EVIDENCE
    attestation_client.tdx_provider.get_quote.assert_awaited_once_with(_bound(nonce))
    attestation_client.nvtrust_provider.get_evidence.assert_awaited_once_with(
        "test-node",
        nonce,
        ["GPU-1", "GPU-2"],
    )


POD_IP_HEADER = "X-Chute-Pod-IP"
POD_DIGEST = "sha256:" + "c" * 64
POD_WORKLOAD = {
    "image_digest": POD_DIGEST,
    "chute_id": "chute-1",
    "config_id": "cfg-1",
}


@pytest.fixture
def pod_digest(monkeypatch):
    """Stub the runtime lookup; records the addresses it was asked about."""
    lookup = AsyncMock(return_value=CallerWorkload(**POD_WORKLOAD, gpus=POD_GPUS))
    monkeypatch.setattr("sek8s.services.attestation.caller_workload", lookup)
    return lookup


def test_attest_without_a_chute_pod_address_binds_the_evidence_but_no_digest(
    attestation_client, pod_digest
):
    nonce = "a" * 64
    response = attestation_client.get("/attest", params={"nonce": nonce})

    assert response.status_code == 200
    assert "workload" not in response.json()
    attestation_client.tdx_provider.get_quote.assert_awaited_once_with(_bound(nonce))
    pod_digest.assert_not_awaited()


def test_attest_for_a_pod_binds_its_workload_and_evidence_into_the_quote(
    attestation_client, pod_digest
):
    nonce = "a" * 64
    response = attestation_client.get(
        "/attest", params={"nonce": nonce}, headers={POD_IP_HEADER: "10.42.0.20"}
    )

    assert response.status_code == 200
    assert response.json()["workload"] == POD_WORKLOAD
    attestation_client.tdx_provider.get_quote.assert_awaited_once_with(
        _bound(nonce, POD_WORKLOAD)
    )
    assert pod_digest.await_args.args[0] == "10.42.0.20"


def test_attest_for_a_pod_covers_exactly_its_own_gpus_whatever_it_asks_for(
    attestation_client, pod_digest
):
    nonce = "a" * 64
    attestation_client.get(
        "/attest",
        params={"nonce": nonce, "gpu_ids": "GPU-1,GPU-2"},
        headers={POD_IP_HEADER: "10.42.0.20"},
    )

    # The GPU evidence nonce is the caller's, unbound.
    attestation_client.nvtrust_provider.get_evidence.assert_awaited_once_with(
        "test-node", nonce, POD_GPUS
    )


def test_devices_for_a_pod_describe_exactly_its_own_gpus_whatever_it_asks_for(
    attestation_client, pod_digest
):
    response = attestation_client.get(
        "/devices",
        params={"gpu_ids": "GPU-d52bd152-0847-8ba8-ca49-e07ec1f002e6"},
        headers={POD_IP_HEADER: "10.42.0.20"},
    )

    assert response.status_code == 200
    assert attestation_client.gpu_provider.calls == [POD_GPUS]
    assert pod_digest.await_args.args[0] == "10.42.0.20"


@pytest.mark.parametrize("route", ["/attest", "/devices"])
def test_pod_without_a_chute_workload_gets_no_quote(
    attestation_client, pod_digest, route
):
    pod_digest.side_effect = WorkloadDigestError("Pod has no 'chute' container")
    response = attestation_client.get(
        route, params={"nonce": "a" * 64}, headers={POD_IP_HEADER: "10.42.0.20"}
    )

    assert response.status_code == 403
    attestation_client.tdx_provider.get_quote.assert_not_awaited()


@pytest.mark.parametrize("route", ["/attest", "/devices"])
def test_unreadable_runtime_gets_a_pod_no_quote(attestation_client, pod_digest, route):
    pod_digest.side_effect = WorkloadRuntimeError("Could not read the runtime")
    response = attestation_client.get(
        route, params={"nonce": "a" * 64}, headers={POD_IP_HEADER: "10.42.0.20"}
    )

    assert response.status_code == 500
    attestation_client.tdx_provider.get_quote.assert_not_awaited()


@pytest.mark.parametrize("route", ["/attest"])
def test_pod_request_with_an_invalid_nonce_is_refused_before_the_lookup(
    attestation_client, pod_digest, route
):
    response = attestation_client.get(
        route, params={"nonce": "abc"}, headers={POD_IP_HEADER: "10.42.0.20"}
    )

    assert response.status_code == 400
    pod_digest.assert_not_awaited()
