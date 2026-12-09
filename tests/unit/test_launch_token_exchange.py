"""A new chute Pod's launch token is exchanged for one bound to this VM and read from a Secret.

The original moves to the Pod's chutes.ai/launch-token annotation; any failure leaves the Pod as
written.
"""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from sek8s import launch_token
from sek8s.config import AdmissionConfig
from sek8s.launch_token import LaunchTokenExchanger
from sek8s.services.admission_controller import AdmissionWebhookServer


def _token(claims):
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


TOKEN = _token({"sub": "cfg-1", "chute_id": "chute-1"})
OWNER = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "name": "chute-job",
    "uid": "job-uid",
    "controller": True,
    "blockOwnerDeletion": True,
}


def _pod(env=None, annotations=None, owners=(OWNER,)):
    metadata = {"generateName": "chute-", "ownerReferences": list(owners)}
    if annotations is not None:
        metadata["annotations"] = annotations
    return {
        "metadata": metadata,
        "spec": {
            "containers": [
                {
                    "name": "sidecar",
                    "env": [{"name": "CHUTES_LAUNCH_JWT", "value": "other"}],
                },
                {
                    "name": "chute",
                    "env": (
                        env
                        if env is not None
                        else [
                            {"name": "HF_HOME", "value": "/cache"},
                            {"name": "CHUTES_LAUNCH_JWT", "value": TOKEN},
                        ]
                    ),
                },
            ]
        },
    }


def _request(pod=None, **fields):
    return {
        "uid": "u1",
        "operation": "CREATE",
        "namespace": "chutes",
        "kind": {"kind": "Pod"},
        "object": pod or _pod(),
        **fields,
    }


@pytest.fixture
def config(tmp_path):
    return AdmissionConfig(
        VALIDATOR_BASE_URL="https://cvm.example/",
        KUBE_API_URL="https://127.0.0.1:6443",
        KUBE_CREDENTIALS_DIR=str(tmp_path),
    )


@pytest.fixture
def exchanger(config, monkeypatch):
    """The exchanger with the validator and API server calls recorded."""
    exchanger = LaunchTokenExchanger(config)
    monkeypatch.setattr(exchanger, "_exchange", AsyncMock(return_value="exchanged"))
    monkeypatch.setattr(exchanger, "_store", AsyncMock())
    return exchanger


# --- the patches ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_token_is_read_from_its_secret_and_the_original_annotated(exchanger):
    patches = await exchanger.build_patches(_request())

    assert patches == [
        {
            "op": "replace",
            "path": "/spec/containers/1/env/1",
            "value": {
                "name": "CHUTES_LAUNCH_JWT",
                "valueFrom": {
                    "secretKeyRef": {"name": "chute-launch-cfg-1", "key": "token"}
                },
            },
        },
        {
            "op": "add",
            "path": "/metadata/annotations",
            "value": {"chutes.ai/launch-token": TOKEN},
        },
    ]
    exchanger._exchange.assert_awaited_once_with("cfg-1", TOKEN)
    owner = {k: OWNER[k] for k in ("apiVersion", "kind", "name", "uid")}
    exchanger._store.assert_awaited_once_with("cfg-1", "exchanged", owner)


@pytest.mark.asyncio
async def test_an_annotation_already_there_is_replaced(exchanger):
    pod = _pod(annotations={"chutes.ai/launch-token": "planted", "other": "x"})

    patches = await exchanger.build_patches(_request(pod))

    assert patches[1] == {
        "op": "add",
        "path": "/metadata/annotations/chutes.ai~1launch-token",
        "value": TOKEN,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_fields",
    [
        pytest.param({"operation": "UPDATE"}, id="update"),
        pytest.param({"namespace": "default"}, id="other-namespace"),
        pytest.param({"kind": {"kind": "Job"}}, id="job"),
        pytest.param({"dryRun": True}, id="dry-run"),
        pytest.param(
            {
                "object": _pod(
                    env=[
                        {
                            "name": "CHUTES_LAUNCH_JWT",
                            "valueFrom": {
                                "secretKeyRef": {"name": "chute-launch-cfg-1"}
                            },
                        }
                    ]
                )
            },
            id="already-moved",
        ),
        pytest.param({"object": _pod(env=[])}, id="no-token"),
        pytest.param({"object": _pod(owners=())}, id="no-controller"),
        pytest.param(
            {"object": _pod(env=[{"name": "CHUTES_LAUNCH_JWT", "value": "not-a-jwt"}])},
            id="no-config-id",
        ),
    ],
)
async def test_a_pod_that_is_not_a_new_chute_with_a_plain_token_is_left_alone(
    exchanger, request_fields
):
    assert await exchanger.build_patches(_request(**request_fields)) == []
    exchanger._exchange.assert_not_awaited()
    exchanger._store.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["_exchange", "_store"])
async def test_a_failed_exchange_leaves_the_pod_as_written(exchanger, failing):
    getattr(exchanger, failing).side_effect = RuntimeError("down")

    assert await exchanger.build_patches(_request()) == []


# --- the calls --------------------------------------------------------------------------


@pytest.fixture
def http(monkeypatch):
    """aiohttp answering every POST with ``status`` and ``payload``; records each request."""
    calls = []
    answer = SimpleNamespace(status=200, payload={"token": "exchanged"})

    class _Response:
        async def __aenter__(self):
            return SimpleNamespace(
                status=answer.status,
                json=AsyncMock(return_value=answer.payload),
                text=AsyncMock(return_value="body"),
            )

        async def __aexit__(self, *_):
            return None

    class _Session:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return _Response()

    contexts = []

    def _context(cafile):
        context = MagicMock()
        contexts.append((cafile, context))
        return context

    monkeypatch.setattr(launch_token.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(launch_token.aiohttp, "TCPConnector", MagicMock())
    monkeypatch.setattr(launch_token.ssl, "create_default_context", _context)
    answer.calls, answer.contexts = calls, contexts
    return answer


@pytest.mark.asyncio
async def test_the_exchange_presents_the_vm_identity_to_the_validator(config, http):
    token = await LaunchTokenExchanger(config)._exchange("cfg-1", TOKEN)

    assert token == "exchanged"
    assert http.calls == [
        (
            "https://cvm.example/instances/launch_config/cfg-1/exchange",
            {"json": {"token": TOKEN}},
        )
    ]
    cafile, context = http.contexts[0]
    assert cafile == str(config.tls_roots_path)
    context.load_cert_chain.assert_called_once_with(
        certfile=str(config.mtls_cert_path), keyfile=str(config.mtls_key_path)
    )


@pytest.mark.asyncio
async def test_a_refused_exchange_raises(config, http):
    http.status = 403

    with pytest.raises(RuntimeError, match="403"):
        await LaunchTokenExchanger(config)._exchange("cfg-1", TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [201, 409])
async def test_the_secret_is_created_owned_by_the_pods_controller(
    config, http, tmp_path, status
):
    (tmp_path / "token").write_text("sa-token\n")
    (tmp_path / "ca.crt").write_text("ca")
    http.status = status

    await LaunchTokenExchanger(config)._store("cfg-1", "exchanged", {"uid": "job-uid"})

    url, kwargs = http.calls[0]
    assert url == "https://127.0.0.1:6443/api/v1/namespaces/chutes/secrets"
    assert kwargs["headers"] == {"Authorization": "Bearer sa-token"}
    assert kwargs["json"]["metadata"] == {
        "name": "chute-launch-cfg-1",
        "namespace": "chutes",
        "ownerReferences": [{"uid": "job-uid"}],
    }
    assert kwargs["json"]["stringData"] == {"token": "exchanged"}
    assert http.contexts[0][0] == str(tmp_path / "ca.crt")


@pytest.mark.asyncio
async def test_a_refused_secret_raises(config, http, tmp_path):
    (tmp_path / "token").write_text("sa-token")
    (tmp_path / "ca.crt").write_text("ca")
    http.status = 403

    with pytest.raises(RuntimeError, match="403"):
        await LaunchTokenExchanger(config)._store(
            "cfg-1", "exchanged", {"uid": "job-uid"}
        )


# --- through the webhook ----------------------------------------------------------------


def test_the_mutating_webhook_applies_the_exchange(config, monkeypatch):
    server = AdmissionWebhookServer(config)
    monkeypatch.setattr(
        server.controller.launch_tokens,
        "_exchange",
        AsyncMock(return_value="exchanged"),
    )
    monkeypatch.setattr(server.controller.launch_tokens, "_store", AsyncMock())

    response = TestClient(server.app).post("/mutate", json={"request": _request()})

    patches = json.loads(base64.b64decode(response.json()["response"]["patch"]))
    assert {"op": "replace", "path": "/spec/containers/1/env/1"}.items() <= patches[
        -2
    ].items()
    assert patches[-1]["path"] == "/metadata/annotations"
