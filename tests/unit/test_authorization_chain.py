"""The kube-apiserver authorization chain k3s-pre-start passes as --authorization-config.

Pod-log requests in `chutes` from users outside system:masters reach the admission controller's
webhook, and are refused when it cannot answer. Every other request goes Node, then RBAC.
"""

from pathlib import Path

import yaml
from jinja2 import Template

TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "ansible/guest/roles/cleanup-orchestration/templates/authorization-config.yaml.j2"
)


def _config():
    return yaml.safe_load(Template(TEMPLATE.read_text()).render())


def test_chain_is_node_then_the_webhook_then_rbac():
    config = _config()

    assert config["kind"] == "AuthorizationConfiguration"
    assert [a["type"] for a in config["authorizers"]] == ["Node", "Webhook", "RBAC"]


def test_the_webhook_refuses_when_it_cannot_answer():
    webhook = _config()["authorizers"][1]["webhook"]

    assert webhook["failurePolicy"] == "Deny"


def test_the_webhook_is_asked_only_about_chute_pod_logs_from_non_admins():
    conditions = {
        c["expression"]
        for c in _config()["authorizers"][1]["webhook"]["matchConditions"]
    }

    assert conditions == {
        "has(request.resourceAttributes)",
        "request.resourceAttributes.namespace == 'chutes'",
        "request.resourceAttributes.resource == 'pods'",
        "request.resourceAttributes.subresource == 'log'",
        "!('system:masters' in request.groups)",
    }
