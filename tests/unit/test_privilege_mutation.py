"""The securityContext patches the mutating webhook builds for a new Pod in chutes namespace.

Every container and init container ends up with allowPrivilegeEscalation: false and without
its default capabilities; cache-init keeps the default set less NET_RAW.
"""

import pytest

from sek8s.services.admission_controller import AdmissionWebhookServer

build = AdmissionWebhookServer._build_privilege_patches

NO_PRIVILEGES = {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}


def _req(containers, init_containers=None, kind="Pod", operation="CREATE"):
    spec = {"containers": containers}
    if init_containers is not None:
        spec["initContainers"] = init_containers
    return {"kind": {"kind": kind}, "operation": operation, "object": {"spec": spec}}


def _container(name="chute", security_context=None):
    container = {"name": name, "image": "registry.example/owner/app:1"}
    if security_context is not None:
        container["securityContext"] = security_context
    return container


def test_container_without_a_security_context_gets_one():
    assert build(_req([_container()])) == [
        {
            "op": "add",
            "path": "/spec/containers/0/securityContext",
            "value": NO_PRIVILEGES,
        }
    ]


def test_other_security_context_fields_and_added_capabilities_are_kept():
    current = {"runAsUser": 1000, "capabilities": {"add": ["IPC_LOCK"]}}

    (patch,) = build(_req([_container(security_context=current)]))

    assert patch["value"] == {
        "runAsUser": 1000,
        "allowPrivilegeEscalation": False,
        "capabilities": {"add": ["IPC_LOCK"], "drop": ["ALL"]},
    }


def test_a_partial_drop_list_becomes_all():
    current = {"capabilities": {"drop": ["NET_RAW", "MKNOD"]}}

    (patch,) = build(_req([_container(security_context=current)]))

    assert patch["value"]["capabilities"] == {"drop": ["ALL"]}


def test_privilege_escalation_set_true_becomes_false():
    current = {"allowPrivilegeEscalation": True, "capabilities": {"drop": ["ALL"]}}

    (patch,) = build(_req([_container(security_context=current)]))

    assert patch["value"]["allowPrivilegeEscalation"] is False


@pytest.mark.parametrize("drop", [["ALL"], ["all"], ["NET_RAW", "ALL"]])
def test_container_that_already_has_both_fields_is_not_patched(drop):
    current = {"allowPrivilegeEscalation": False, "capabilities": {"drop": drop}}

    assert build(_req([_container(security_context=current)])) == []


def test_every_container_and_init_container_is_patched_at_its_own_path():
    patches = build(
        _req(
            [_container("chute"), _container("sidecar")],
            [_container("setup")],
        )
    )

    assert [p["path"] for p in patches] == [
        "/spec/containers/0/securityContext",
        "/spec/containers/1/securityContext",
        "/spec/initContainers/0/securityContext",
    ]
    assert all(p["value"] == NO_PRIVILEGES for p in patches)


def test_cache_init_keeps_its_default_capabilities_less_net_raw():
    current = {"runAsUser": 0, "runAsGroup": 0}

    (patch,) = build(
        _req(
            [_container(security_context=NO_PRIVILEGES)],
            [_container("cache-init", current)],
        )
    )

    assert patch == {
        "op": "add",
        "path": "/spec/initContainers/0/securityContext",
        "value": {
            "runAsUser": 0,
            "runAsGroup": 0,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["NET_RAW"]},
        },
    }


def test_cache_init_drop_list_gains_net_raw():
    current = {"capabilities": {"drop": ["MKNOD"]}}

    (patch,) = build(_req([], [_container("cache-init", current)]))

    assert patch["value"]["capabilities"] == {"drop": ["MKNOD", "NET_RAW"]}


@pytest.mark.parametrize("drop", [["NET_RAW"], ["CAP_NET_RAW"], ["net_raw"], ["ALL"]])
def test_cache_init_that_already_drops_net_raw_is_not_patched(drop):
    current = {"allowPrivilegeEscalation": False, "capabilities": {"drop": drop}}

    assert build(_req([], [_container("cache-init", current)])) == []


@pytest.mark.parametrize(
    "kind, operation",
    [("Pod", "UPDATE"), ("Job", "CREATE"), ("Deployment", "CREATE")],
)
def test_only_pod_create_is_patched(kind, operation):
    assert build(_req([_container()], kind=kind, operation=operation)) == []


@pytest.mark.parametrize("obj", [None, {}, {"spec": None}, {"spec": {}}])
def test_request_without_containers_is_not_patched(obj):
    assert build({"kind": {"kind": "Pod"}, "operation": "CREATE", "object": obj}) == []
