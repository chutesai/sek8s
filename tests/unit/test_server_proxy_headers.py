"""Servers take the client address from the connection, not from forwarded headers.

The attestation proxy's internal port names the calling pod by its address, so a header must not
be able to change it.
"""

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sek8s_common.config import ServerConfig
from sek8s_common.server import WebServer


class _Server(WebServer):
    def _setup_routes(self):
        async def peer(request: Request):
            return {"host": request.client.host if request.client else None}

        self.app.add_api_route("/peer", peer, methods=["GET"])


@pytest.mark.parametrize(
    "config",
    [
        ServerConfig(port=8444, REQUIRE_TLS=False),
        ServerConfig(uds_path="/tmp/x.sock"),
    ],
    ids=["tcp", "uds"],
)
def test_uvicorn_does_not_trust_forwarded_headers(config):
    assert _Server(config)._uvicorn_kwargs()["proxy_headers"] is False


def test_the_app_itself_does_not_rewrite_the_client_from_headers():
    client = TestClient(_Server(ServerConfig(port=8444, REQUIRE_TLS=False)).app)

    response = client.get("/peer", headers={"X-Forwarded-For": "10.42.0.99"})

    assert response.json()["host"] != "10.42.0.99"
