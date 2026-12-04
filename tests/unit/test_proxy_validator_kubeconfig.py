"""
GET /kubeconfig on the proxy's external port returns the validator user's kubeconfig.

Driven through real FastAPI routing and the real authorize() dependency: the route answers the
allowed validator key signing the "kubeconfig" purpose, and nobody else. The internal port does
not serve it.
"""

import base64
import json
import time

import httpx
import pytest
from attestation_proxy.service import ExternalProxyServer, InternalProxyServer
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from fastapi import FastAPI, Request
from substrateinterface import Keypair

VALIDATOR = Keypair.create_from_seed("0x" + "01" * 32)
MINER = Keypair.create_from_seed("0x" + "02" * 32)
OTHER = Keypair.create_from_seed("0x" + "03" * 32)

KUBECONFIG = "apiVersion: v1\nkind: Config\nusers:\n- name: validator\n"


def _with_body_hash(app):
    @app.middleware("http")
    async def add_body_sha256(request: Request, call_next):
        request.state.body_sha256 = None
        return await call_next(request)

    return app


@pytest.fixture
def external(monkeypatch, tmp_path):
    monkeypatch.setenv("ALLOWED_VALIDATORS", VALIDATOR.ss58_address)
    monkeypatch.setenv("MINER_SS58", MINER.ss58_address)
    path = tmp_path / "kubeconfig"
    path.write_text(KUBECONFIG)

    srv = ExternalProxyServer.__new__(ExternalProxyServer)
    srv.server_name = "EXTERNAL"
    srv._private_key = generate_private_key(public_exponent=65537, key_size=2048)
    srv._miner_keypair = None
    srv._validator_kubeconfig_path = str(path)
    srv.app = _with_body_hash(FastAPI())
    srv._setup_routes()
    return srv


def _client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://proxy"
    )


def _headers(keypair, purpose="kubeconfig", nonce=None):
    nonce = nonce or str(int(time.time()))
    signature = keypair.sign(f"{keypair.ss58_address}:{nonce}:{purpose}").hex()
    return {
        "X-Chutes-Hotkey": keypair.ss58_address,
        "X-Chutes-Nonce": nonce,
        "X-Chutes-Signature": signature,
    }


@pytest.mark.asyncio
async def test_validator_key_receives_the_kubeconfig(external):
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(VALIDATOR))

    assert response.status_code == 200
    assert response.json() == {"kubeconfig": KUBECONFIG}


@pytest.mark.asyncio
async def test_response_body_is_signed_with_the_proxy_key(external):
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(VALIDATOR))

    external._private_key.public_key().verify(
        base64.b64decode(response.headers["X-Signature"]),
        response.content,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    assert json.loads(response.content)["kubeconfig"] == KUBECONFIG


@pytest.mark.asyncio
async def test_response_carries_no_miner_hotkey_headers(external):
    external._miner_keypair = MINER
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(VALIDATOR))

    assert response.status_code == 200
    assert "X-Chutes-Hotkey" not in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("keypair", [MINER, OTHER], ids=["miner", "other"])
async def test_other_keys_are_refused(external, keypair):
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(keypair))

    assert response.status_code == 401
    assert "kubeconfig" not in response.text


@pytest.mark.asyncio
async def test_signature_for_another_purpose_is_refused(external):
    async with _client(external.app) as c:
        response = await c.get(
            "/kubeconfig", headers=_headers(VALIDATOR, purpose="attest")
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_request_without_headers_is_refused(external):
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig")

    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", ["absent-file", None])
async def test_unavailable_kubeconfig_answers_503(external, tmp_path, configured):
    external._validator_kubeconfig_path = (
        str(tmp_path / configured) if configured else None
    )
    async with _client(external.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(VALIDATOR))

    assert response.status_code == 503
    assert response.json() == {"detail": "Validator kubeconfig not available"}


@pytest.mark.asyncio
async def test_internal_port_does_not_serve_the_route():
    srv = InternalProxyServer.__new__(InternalProxyServer)
    srv.server_name = "INTERNAL"
    srv.app = _with_body_hash(FastAPI())
    srv._setup_routes()

    async with _client(srv.app) as c:
        response = await c.get("/kubeconfig", headers=_headers(VALIDATOR))

    assert response.status_code == 404
