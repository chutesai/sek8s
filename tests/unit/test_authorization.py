"""Unit tests for the /authorize endpoint (authorization webhook)."""

import pytest
from httpx import ASGITransport, AsyncClient

from sek8s.services.admission_controller import AdmissionWebhookServer


def _subject_access_review(
    user: str,
    resource: str = "pods",
    subresource: str = "log",
    namespace: str = "chutes",
    name: str = "some-pod",
    verb: str = "get",
    groups: tuple = ("system:authenticated",),
) -> dict:
    return {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            "user": user,
            "groups": list(groups),
            "resourceAttributes": {
                "namespace": namespace,
                "verb": verb,
                "resource": resource,
                "subresource": subresource,
                "name": name,
                "group": "",
                "version": "v1",
            },
        },
    }


@pytest.fixture
def authz_client(webhook_server: AdmissionWebhookServer):
    """AsyncClient wired to the admission controller app."""
    transport = ASGITransport(app=webhook_server.app)
    return AsyncClient(transport=transport, base_url="https://test")


async def _status(client, review) -> dict:
    resp = await client.post("/authorize", json=review)
    assert resp.status_code == 200
    return resp.json()["status"]


def _is_no_opinion(status: dict) -> bool:
    return status["allowed"] is False and status.get("denied") is not True


def _is_denied(status: dict) -> bool:
    return status["allowed"] is False and status.get("denied") is True


# ---------------------------------------------------------------------------
# Denied: any pod log in chutes, which holds only chute workloads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user",
    [
        "miner",
        "validator",
        "system:serviceaccount:chutes-system:agent",
        "system:serviceaccount:chutes:default",
        "system:k3s-supervisor",
    ],
)
@pytest.mark.parametrize(
    "name",
    ["chute-dep-1-x7k2p", "agent-6f886cb54d-vfxx5", "failed-chute-cleanup-1", ""],
)
async def test_deny_pod_logs_in_chutes(authz_client, user, name):
    review = _subject_access_review(user=user, name=name)

    assert _is_denied(await _status(authz_client, review))


@pytest.mark.asyncio
async def test_denial_names_the_pod(authz_client):
    review = _subject_access_review(user="miner", name="chute-dep-1-x7k2p")

    status = await _status(authz_client, review)

    assert "'chute-dep-1-x7k2p'" in status["reason"]


@pytest.mark.asyncio
async def test_no_opinion_for_cluster_admin(authz_client):
    review = _subject_access_review(
        user="system:admin", groups=("system:masters", "system:authenticated")
    )

    assert _is_no_opinion(await _status(authz_client, review))


# ---------------------------------------------------------------------------
# NoOpinion: other namespaces, including the chart's own chutes-system
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "namespace, name",
    [
        ("chutes-system", "agent-6f886cb54d-vfxx5"),
        ("chutes-system", "failed-chute-cleanup-29578898-8hdnn"),
        ("attestation-system", "attestation-proxy-abc"),
        ("kube-system", "coredns-abc123"),
        ("gpu-operator", "gpu-operator-pod-xyz"),
    ],
)
@pytest.mark.parametrize("user", ["miner", "validator"])
async def test_no_opinion_outside_chutes(authz_client, namespace, name, user):
    review = _subject_access_review(user=user, namespace=namespace, name=name)

    assert _is_no_opinion(await _status(authz_client, review))


# ---------------------------------------------------------------------------
# NoOpinion: other resources and subresources in chutes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource, subresource",
    [("pods", ""), ("pods", "status"), ("services", ""), ("configmaps", "")],
)
async def test_no_opinion_for_other_resources_in_chutes(
    authz_client, resource, subresource
):
    review = _subject_access_review(
        user="miner", resource=resource, subresource=subresource
    )

    assert _is_no_opinion(await _status(authz_client, review))


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_opinion_non_resource_request(authz_client):
    """Non-resource requests (no resourceAttributes) should get NoOpinion."""
    review = {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            "user": "miner",
            "nonResourceAttributes": {"path": "/healthz", "verb": "get"},
        },
    }

    assert _is_no_opinion(await _status(authz_client, review))


@pytest.mark.asyncio
async def test_missing_groups_is_denied(authz_client):
    review = _subject_access_review(user="miner")
    del review["spec"]["groups"]

    assert _is_denied(await _status(authz_client, review))


@pytest.mark.asyncio
async def test_malformed_json(authz_client):
    """Malformed input must fail closed (denied), not pass through."""
    resp = await authz_client.post(
        "/authorize", content=b"not-json", headers={"content-type": "application/json"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"]["denied"] is True
    assert body["status"]["allowed"] is False


@pytest.mark.asyncio
async def test_empty_spec(authz_client):
    review = {"apiVersion": "authorization.k8s.io/v1", "kind": "SubjectAccessReview"}

    assert _is_no_opinion(await _status(authz_client, review))
