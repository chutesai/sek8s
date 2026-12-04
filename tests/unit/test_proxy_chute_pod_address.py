"""The chute pod address header on requests the proxy forwards to the host service.

The internal port sets it to the address the request arrived from, replacing whatever the
request carried. The external port never forwards one.
"""

import inspect

import httpx
import pytest
from attestation_proxy.config import AttestationProxyConfig
from attestation_proxy.service import (
    BaseProxyServer,
    ExternalProxyServer,
    InternalProxyServer,
    SharedProxyResources,
)
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from fastapi import FastAPI, Response
from sek8s_common.constants import CHUTE_POD_IP_HEADER

ROUTES = ["/server/attest", "/server/quote", "/server/tdx/quote", "/server/devices"]


@pytest.fixture
def forwarded(monkeypatch):
    """Stub the socket hop; records the headers each forwarded request carried."""
    seen = []

    async def fake(self, *, headers, **kwargs):
        seen.append(headers)
        return Response(content=b"{}", status_code=200)

    monkeypatch.setattr(BaseProxyServer, "proxy_request", fake)
    return seen


def _shared():
    return SharedProxyResources(
        AttestationProxyConfig.model_construct(
            evidence_concurrency=1, evidence_queue_timeout=30.0
        )
    )


def _internal():
    srv = InternalProxyServer.__new__(InternalProxyServer)
    srv.shared = _shared()
    srv.server_name = "INTERNAL"
    srv.app = FastAPI()
    srv._setup_routes()
    return srv.app


def _external():
    srv = ExternalProxyServer.__new__(ExternalProxyServer)
    srv.shared = _shared()
    srv.server_name = "EXTERNAL"
    srv._private_key = generate_private_key(public_exponent=65537, key_size=2048)
    srv._miner_keypair = None
    srv._validator_kubeconfig_path = None
    srv.app = FastAPI()
    srv._setup_routes()
    for handler in (
        srv.proxy_evidence_authenticated,
        srv.proxy_to_host_service_authenticated,
        srv.proxy_devices_authenticated,
    ):
        dep = inspect.signature(handler).parameters["_auth"].default.dependency
        srv.app.dependency_overrides[dep] = lambda: True
    return srv.app


def _client(app, address="10.42.0.20"):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(address, 40000)),
        base_url="http://proxy",
    )


def _chute_pod_values(headers):
    return [v for k, v in headers.items() if k.lower() == CHUTE_POD_IP_HEADER.lower()]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTES)
async def test_internal_port_sets_the_address_the_request_arrived_from(
    forwarded, route
):
    async with _client(_internal(), address="10.42.0.20") as c:
        response = await c.get(route, params={"nonce": "n"})

    assert response.status_code == 200
    assert _chute_pod_values(forwarded[0]) == ["10.42.0.20"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", [CHUTE_POD_IP_HEADER, CHUTE_POD_IP_HEADER.lower(), "X-CHUTE-POD-IP"]
)
async def test_internal_port_replaces_a_value_the_request_carried(forwarded, name):
    async with _client(_internal(), address="10.42.0.20") as c:
        await c.get("/server/attest", headers={name: "10.42.0.99"})

    assert _chute_pod_values(forwarded[0]) == ["10.42.0.20"]


@pytest.mark.asyncio
async def test_internal_port_ignores_forwarding_headers(forwarded):
    async with _client(_internal(), address="10.42.0.20") as c:
        await c.get(
            "/server/attest",
            headers={"X-Forwarded-For": "10.42.0.99", "X-Real-IP": "10.42.0.99"},
        )

    assert _chute_pod_values(forwarded[0]) == ["10.42.0.20"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTES)
async def test_external_port_forwards_no_chute_pod_address(forwarded, route):
    async with _client(_external()) as c:
        response = await c.get(
            route, params={"nonce": "n"}, headers={CHUTE_POD_IP_HEADER: "10.42.0.99"}
        )

    assert response.status_code == 200
    assert _chute_pod_values(forwarded[0]) == []
