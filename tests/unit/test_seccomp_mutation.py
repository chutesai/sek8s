"""The mutating webhook sets the user-workload seccomp profile on a new Pod in chutes namespace."""

import pytest

from sek8s.services.admission_controller import (
    CHUTES_SECCOMP_PROFILE,
    AdmissionWebhookServer,
)

build = AdmissionWebhookServer._build_seccomp_patches


def _req(spec, kind="Pod", operation="CREATE"):
    return {"kind": {"kind": kind}, "operation": operation, "object": {"spec": spec}}


def test_pod_without_a_security_context_gets_one_with_the_profile():
    assert build(_req({"containers": []})) == [
        {
            "op": "add",
            "path": "/spec/securityContext",
            "value": {"seccompProfile": CHUTES_SECCOMP_PROFILE},
        }
    ]


def test_profile_is_added_beside_the_existing_pod_security_context():
    (patch,) = build(_req({"securityContext": {"runAsUser": 1000}}))

    assert patch == {
        "op": "add",
        "path": "/spec/securityContext/seccompProfile",
        "value": CHUTES_SECCOMP_PROFILE,
    }


@pytest.mark.parametrize(
    "profile",
    [
        {"type": "Unconfined"},
        {"type": "RuntimeDefault"},
        {"type": "Localhost", "localhostProfile": "other.json"},
    ],
)
def test_another_pod_level_profile_is_replaced(profile):
    (patch,) = build(_req({"securityContext": {"seccompProfile": profile}}))

    assert patch["path"] == "/spec/securityContext/seccompProfile"
    assert patch["value"] == CHUTES_SECCOMP_PROFILE


def test_pod_that_already_has_the_profile_is_not_patched():
    spec = {"securityContext": {"seccompProfile": dict(CHUTES_SECCOMP_PROFILE)}}

    assert build(_req(spec)) == []


def test_profile_is_user_workload_from_the_kubelet_directory():
    assert CHUTES_SECCOMP_PROFILE == {
        "type": "Localhost",
        "localhostProfile": "user-workload.json",
    }


@pytest.mark.parametrize(
    "kind, operation", [("Pod", "UPDATE"), ("Job", "CREATE"), ("Deployment", "CREATE")]
)
def test_only_pod_create_is_patched(kind, operation):
    assert build(_req({}, kind=kind, operation=operation)) == []


@pytest.mark.parametrize("obj", [None, {}, {"spec": None}])
def test_request_without_a_spec_gets_the_profile(obj):
    req = {"kind": {"kind": "Pod"}, "operation": "CREATE", "object": obj}

    assert build(req)[0]["path"] == "/spec/securityContext"
