"""Unit tests for the automountServiceAccountToken mutation logic (chutes namespace)."""

import pytest

from sek8s.services.admission_controller import AdmissionWebhookServer

build = AdmissionWebhookServer._build_sa_token_patches

AGENT_LABELS = {"app.kubernetes.io/name": "agent"}
AGENT_IMAGE = "parachutes/chutes-agent:k3s-latest"


def _spec(image: str, automount=None) -> dict:
    spec: dict = {"containers": [{"name": "c", "image": image}]}
    if automount is not None:
        spec["automountServiceAccountToken"] = automount
    return spec


def _pod_req(labels: dict, image: str, automount=None) -> dict:
    return {
        "kind": {"kind": "Pod"},
        "object": {"metadata": {"labels": labels}, "spec": _spec(image, automount)},
    }


def _template_req(kind: str, labels: dict, image: str, automount=None) -> dict:
    return {
        "kind": {"kind": kind},
        "object": {
            "metadata": {"name": "test"},
            "spec": {
                "template": {
                    "metadata": {"labels": labels},
                    "spec": _spec(image, automount),
                }
            },
        },
    }


@pytest.mark.parametrize("automount", [None, True])
def test_pod_gets_automount_false(automount):
    assert build(_pod_req({"app": "web"}, "nginx:latest", automount)) == [
        {"op": "add", "path": "/spec/automountServiceAccountToken", "value": False}
    ]


@pytest.mark.parametrize("automount", [None, True])
def test_agent_labelled_pod_gets_automount_false(automount):
    assert len(build(_pod_req(AGENT_LABELS, AGENT_IMAGE, automount))) == 1


def test_pod_with_automount_false_is_not_patched():
    assert build(_pod_req({"app": "web"}, "nginx:latest", automount=False)) == []


@pytest.mark.parametrize(
    "kind", ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"]
)
@pytest.mark.parametrize(
    "labels, image", [({"app": "web"}, "nginx:latest"), (AGENT_LABELS, AGENT_IMAGE)]
)
def test_template_gets_automount_false(kind, labels, image):
    assert build(_template_req(kind, labels, image)) == [
        {
            "op": "add",
            "path": "/spec/template/spec/automountServiceAccountToken",
            "value": False,
        }
    ]


def test_template_with_automount_false_is_not_patched():
    assert build(_template_req("Job", {}, "busybox:latest", automount=False)) == []


def test_cronjob_template_gets_automount_false():
    req = {
        "kind": {"kind": "CronJob"},
        "object": {
            "spec": {"jobTemplate": {"template": {"spec": _spec("busybox:latest")}}}
        },
    }

    assert build(req) == [
        {
            "op": "add",
            "path": "/spec/jobTemplate/spec/template/spec/automountServiceAccountToken",
            "value": False,
        }
    ]
