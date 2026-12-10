"""A new chute Pod's launch token is exchanged for one bound to this VM and read from a Secret.

The original moves to the Pod's chutes.ai/launch-token annotation; any failure leaves the Pod as
written. Only a token that verifies, names a config and is bound to the chute's pinned image is
exchanged.
"""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi.testclient import TestClient

from sek8s import launch_token
from sek8s.config import AdmissionConfig
from sek8s.launch_token import LaunchTokenExchanger, LaunchTokenRefused
from sek8s.services.admission_controller import AdmissionWebhookServer

# A throwaway key made per run; the config points the exchanger at its public half.
KEY = ec.generate_private_key(ec.SECP256R1())
CONFIG_ID = "0b6e3a8e-5f2c-4d1a-9c3e-7a1b2c3d4e5f"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"registry.chutes.ai/user/chute@{DIGEST}"
CLAIMS = {
    "iss": "chutes",
    "sub": CONFIG_ID,
    "chute_id": "chute-1",
    "image_oci_digest": DIGEST,
}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _token(claims, key=KEY, alg="ES256"):
    signing_input = (
        f"{_b64(json.dumps({'alg': alg}).encode())}.{_b64(json.dumps(claims).encode())}"
    )
    r, s = decode_dss_signature(
        key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    )
    return f"{signing_input}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


TOKEN = _token(CLAIMS)
OWNER = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "name": "chute-job",
    "uid": "job-uid",
    "controller": True,
    "blockOwnerDeletion": True,
}


def _pod(env=None, annotations=None, owners=(OWNER,), image=IMAGE):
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
                    "image": image,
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
    public_key = tmp_path / "launch-token.pub"
    public_key.write_bytes(
        KEY.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return AdmissionConfig(
        VALIDATOR_BASE_URL="https://cvm.example/",
        KUBE_API_URL="https://127.0.0.1:6443",
        KUBE_CREDENTIALS_DIR=str(tmp_path),
        LAUNCH_TOKEN_PUBLIC_KEY_PATH=str(public_key),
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
    patches = await exchanger.build_patches(_request(), [])

    assert patches == [
        {
            "op": "replace",
            "path": "/spec/containers/1/env/1",
            "value": {
                "name": "CHUTES_LAUNCH_JWT",
                "valueFrom": {
                    "secretKeyRef": {
                        "name": f"chute-launch-{CONFIG_ID}",
                        "key": "token",
                    }
                },
            },
        },
        {
            "op": "add",
            "path": "/metadata/annotations",
            "value": {"chutes.ai/launch-token": TOKEN},
        },
    ]
    exchanger._exchange.assert_awaited_once_with(CONFIG_ID, TOKEN)
    owner = {k: OWNER[k] for k in ("apiVersion", "kind", "name", "uid")}
    exchanger._store.assert_awaited_once_with(CONFIG_ID, "exchanged", owner)


@pytest.mark.asyncio
async def test_an_annotation_already_there_is_replaced(exchanger):
    pod = _pod(annotations={"chutes.ai/launch-token": "planted", "other": "x"})

    patches = await exchanger.build_patches(_request(pod), [])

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
                                "secretKeyRef": {"name": f"chute-launch-{CONFIG_ID}"}
                            },
                        }
                    ]
                )
            },
            id="already-moved",
        ),
        pytest.param({"object": _pod(env=[])}, id="no-token"),
    ],
)
async def test_a_pod_that_is_not_a_new_chute_with_a_plain_token_is_left_alone(
    exchanger, request_fields
):
    assert await exchanger.build_patches(_request(**request_fields), []) == []
    exchanger._exchange.assert_not_awaited()
    exchanger._store.assert_not_awaited()


def _with_token(token, **pod_fields):
    return _request(
        _pod(
            env=[{"name": "CHUTES_LAUNCH_JWT", "value": token}],
            **pod_fields,
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "req",
    [
        pytest.param(_with_token("not-a-jwt"), id="not-a-jwt"),
        pytest.param(
            _with_token(_token(CLAIMS, key=ec.generate_private_key(ec.SECP256R1()))),
            id="another-key",
        ),
        pytest.param(_with_token(_token(CLAIMS, alg="HS256")), id="not-es256"),
        pytest.param(
            _with_token(_token({**CLAIMS, "iss": "other"})), id="other-issuer"
        ),
        pytest.param(
            _with_token(_token({**CLAIMS, "sub": "../servers"})), id="sub-not-uuid"
        ),
        pytest.param(
            _with_token(
                TOKEN, image="registry.chutes.ai/user/other@sha256:" + "b" * 64
            ),
            id="other-image",
        ),
        pytest.param(
            _with_token(TOKEN, image="registry.chutes.ai/user/chute:1"), id="tag-only"
        ),
        pytest.param(
            _with_token(
                _token({k: v for k, v in CLAIMS.items() if k != "image_oci_digest"})
            ),
            id="no-image-digest",
        ),
        pytest.param(_request(_pod(owners=())), id="no-controller"),
    ],
)
async def test_a_token_not_bound_to_this_pod_refuses_the_pod(exchanger, req):
    with pytest.raises(LaunchTokenRefused, match="refused"):
        await exchanger.build_patches(req, [])
    exchanger._exchange.assert_not_awaited()
    exchanger._store.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_token_that_breaks_the_json_parser_refuses_the_pod(exchanger):
    """Deeply nested JSON raises RecursionError, not ValueError; it still only fails to verify."""
    header = _b64(json.dumps({"alg": "ES256"}).encode())
    nested = _b64(b"[" * 100_000 + b"]" * 100_000)

    req = _with_token(f"{header}.{nested}.{_b64(b'x' * 64)}")

    with pytest.raises(LaunchTokenRefused, match="does not verify"):
        await exchanger.build_patches(req, [])
    exchanger._exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_public_key_is_no_key(exchanger, config):
    config.launch_token_public_key_path.write_bytes(b"\xff\xfe not a pem")

    with pytest.raises(LaunchTokenRefused, match="does not verify"):
        await exchanger.build_patches(_request(), [])
    exchanger._exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_token_and_the_image_come_from_the_same_container(exchanger):
    """A token in a second container named chute is not read beside the first one's image.

    The validating policy refuses that pod: it checks every container named chute.
    """
    pod = _pod(env=[{"name": "HF_HOME", "value": "/cache"}])
    pod["spec"]["containers"].append(
        {
            "name": "chute",
            "image": IMAGE,
            "env": [{"name": "CHUTES_LAUNCH_JWT", "value": TOKEN}],
        }
    )

    assert await exchanger.build_patches(_request(pod), []) == []
    exchanger._exchange.assert_not_awaited()


@pytest.mark.asyncio
async def test_without_the_public_key_the_pod_is_refused(exchanger, config):
    config.launch_token_public_key_path.unlink()

    with pytest.raises(LaunchTokenRefused, match="does not verify"):
        await exchanger.build_patches(_request(), [])
    exchanger._exchange.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["_exchange", "_store"])
async def test_a_failed_exchange_refuses_the_pod(exchanger, failing):
    getattr(exchanger, failing).side_effect = RuntimeError(
        "validator answered 404: <html>"
    )

    with pytest.raises(LaunchTokenRefused, match="exchange failed") as refused:
        await exchanger.build_patches(_request(), [])
    # The miner is told the exchange failed, not what the validator answered.
    assert "404" not in str(refused.value)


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
    token = await LaunchTokenExchanger(config)._exchange(CONFIG_ID, TOKEN)

    assert token == "exchanged"
    assert http.calls == [
        (
            f"https://cvm.example/instances/launch_config/{CONFIG_ID}/exchange",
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
        await LaunchTokenExchanger(config)._exchange(CONFIG_ID, TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [201, 409])
async def test_the_secret_is_created_owned_by_the_pods_controller(
    config, http, tmp_path, status
):
    (tmp_path / "token").write_text("sa-token\n")
    (tmp_path / "ca.crt").write_text("ca")
    http.status = status

    await LaunchTokenExchanger(config)._store(
        CONFIG_ID, "exchanged", {"uid": "job-uid"}
    )

    url, kwargs = http.calls[0]
    assert url == "https://127.0.0.1:6443/api/v1/namespaces/chutes/secrets"
    assert kwargs["headers"] == {"Authorization": "Bearer sa-token"}
    assert kwargs["json"]["metadata"] == {
        "name": f"chute-launch-{CONFIG_ID}",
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
            CONFIG_ID, "exchanged", {"uid": "job-uid"}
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


def test_the_mutating_webhook_denies_a_pod_whose_exchange_failed(config, monkeypatch):
    server = AdmissionWebhookServer(config)
    monkeypatch.setattr(
        server.controller.launch_tokens,
        "_exchange",
        AsyncMock(side_effect=RuntimeError("validator answered 404")),
    )

    response = TestClient(server.app).post("/mutate", json={"request": _request()})

    body = response.json()["response"]
    assert body["allowed"] is False
    assert "exchange failed" in body["status"]["message"]
    assert "patch" not in body


@pytest.mark.parametrize(
    ("pinned_to", "exchanged"),
    [
        pytest.param(DIGEST, True, id="the-token-image"),
        pytest.param("sha256:" + "b" * 64, False, id="another-image"),
    ],
)
def test_a_tag_is_checked_as_the_webhook_pins_it(
    config, monkeypatch, pinned_to, exchanged
):
    """The miner writes the chute image by tag; the same webhook call pins it to a digest."""
    server = AdmissionWebhookServer(config)
    pin = {
        "op": "replace",
        "path": "/spec/containers/1/image",
        "value": f"registry.chutes.ai/user/chute@{pinned_to}",
    }
    monkeypatch.setattr(
        server.controller, "build_image_pin_patches", AsyncMock(return_value=[pin])
    )
    monkeypatch.setattr(
        server.controller.launch_tokens,
        "_exchange",
        AsyncMock(return_value="exchanged"),
    )
    monkeypatch.setattr(server.controller.launch_tokens, "_store", AsyncMock())
    pod = _pod(image="registry.chutes.ai/user/chute:1")

    response = TestClient(server.app).post("/mutate", json={"request": _request(pod)})

    body = response.json()["response"]
    assert body["allowed"] is exchanged
    assert server.controller.launch_tokens._exchange.await_count == int(exchanged)
    if exchanged:
        patches = json.loads(base64.b64decode(body["patch"]))
        assert pin in patches
        assert any(p.get("path") == "/metadata/annotations" for p in patches)
