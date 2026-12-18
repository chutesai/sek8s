"""The OPA validator reaches OPA over a unix socket when OPA_SOCKET is set."""

import pytest
import pytest_asyncio
from aiohttp import web

from sek8s.config import AdmissionConfig
from sek8s.validators.opa import OPAValidator

REVIEW = {
    "request": {
        "uid": "1",
        "namespace": "chutes",
        "operation": "CREATE",
        "kind": {"kind": "Pod"},
        "object": {"spec": {"containers": [{"name": "chute", "image": "x"}]}},
    }
}


@pytest.fixture(autouse=True)
def mock_aiohttp_session():
    """These tests talk to a real socket: keep the real aiohttp.ClientSession."""
    yield


@pytest_asyncio.fixture
async def opa_on_socket(tmp_path):
    """A stand-in OPA listening only on a unix socket; records the paths it was asked for."""
    seen = []

    async def deny(request):
        seen.append(request.path)
        body = await request.json()
        violations = ["no"] if body["input"]["request"]["namespace"] == "chutes" else []
        return web.json_response({"result": violations})

    async def health(request):
        seen.append(request.path)
        return web.json_response({})

    app = web.Application()
    app.router.add_post("/v1/data/kubernetes/admission/deny", deny)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    path = tmp_path / "opa.sock"
    await web.UnixSite(runner, str(path)).start()
    yield path, seen
    await runner.cleanup()


def _config(socket):
    return AdmissionConfig(
        OPA_URL="http://127.0.0.1:1",
        OPA_SOCKET=str(socket),
        ENFORCEMENT_MODE="enforce",
    )


@pytest.mark.asyncio
async def test_queries_go_to_the_socket(opa_on_socket):
    path, seen = opa_on_socket
    validator = OPAValidator(_config(path))

    result = await validator.validate(REVIEW)
    await validator.session.close()

    assert not result.allowed
    assert "no" in result.messages[0]
    assert seen == ["/v1/data/kubernetes/admission/deny"]


@pytest.mark.asyncio
async def test_health_check_goes_to_the_socket(opa_on_socket):
    path, seen = opa_on_socket
    validator = OPAValidator(_config(path))

    healthy = await validator.health_check()
    await validator.session.close()

    assert healthy
    assert seen == ["/health"]


@pytest.mark.asyncio
async def test_a_missing_socket_is_refused(tmp_path):
    validator = OPAValidator(_config(tmp_path / "absent.sock"))

    result = await validator.validate(REVIEW)
    await validator.session.close()

    assert not result.allowed


def test_without_a_socket_the_url_is_used():
    validator = OPAValidator(AdmissionConfig(OPA_URL="http://opa.test:8181"))

    assert validator.opa_socket is None
    assert validator.opa_url == "http://opa.test:8181"
