"""The attestation proxy forwards every value of a repeated query parameter (gpu_ids)."""

import httpx
import pytest
from attestation_proxy.config import AttestationProxyConfig
from attestation_proxy.service import (
    BaseProxyServer,
    InternalProxyServer,
    SharedProxyResources,
)
from fastapi import FastAPI, Response


@pytest.fixture
def forwarded(monkeypatch):
    """Stub the upstream hop; records the query parameters each forwarded request carried."""
    seen = []

    async def fake(self, *, params, **kwargs):
        seen.append(params.multi_items())
        return Response(content=b"{}", status_code=200)

    monkeypatch.setattr(BaseProxyServer, "proxy_request", fake)
    return seen


@pytest.mark.asyncio
async def test_repeated_parameters_are_all_forwarded(forwarded):
    srv = InternalProxyServer.__new__(InternalProxyServer)
    srv.shared = SharedProxyResources(
        AttestationProxyConfig.model_construct(
            evidence_concurrency=1, evidence_queue_timeout=30.0
        )
    )
    srv.server_name = "INTERNAL"
    srv.app = FastAPI()
    srv._setup_routes()
    transport = httpx.ASGITransport(app=srv.app, client=("10.42.0.20", 40000))

    async with httpx.AsyncClient(
        transport=transport, base_url="http://proxy"
    ) as client:
        response = await client.get(
            "/server/attest",
            params=[("nonce", "n"), ("gpu_ids", "GPU-a"), ("gpu_ids", "GPU-b")],
        )

    assert response.status_code == 200
    assert forwarded == [[("nonce", "n"), ("gpu_ids", "GPU-a"), ("gpu_ids", "GPU-b")]]
