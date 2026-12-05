# OPA tests: in the chutes namespace, as elsewhere, a user may only rollout-restart a
# Deployment or DaemonSet. The agent Deployment's pods carry a name the pods/log authorizer
# reserves for system workloads, so its template may not be rewritten.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.if
import future.keywords.in

wp_msg := "PATCH on Deployment/DaemonSet may only change spec.template.metadata.annotations[\"kubectl.kubernetes.io/restartedAt\"]"

wp_agent(image, annotations) := {
	"selector": {"matchLabels": {"app": "agent"}},
	"template": {
		"metadata": {"labels": {"app": "agent"}, "annotations": annotations},
		"spec": {"containers": [{"name": "agent", "image": image}]},
	},
}

wp_update(kind, new_spec, user) := {
	"namespace": "chutes",
	"operation": "UPDATE",
	"kind": {"kind": kind},
	"object": {"metadata": {"name": "agent"}, "spec": new_spec},
	"oldObject": {"metadata": {"name": "agent"}, "spec": wp_agent("parachutes/chutes-agent:1", {})},
	"userInfo": {"username": user},
}

test_deny_rewriting_the_agent_template_in_chutes if {
	req := wp_update("Deployment", wp_agent("parachutes/other:1", {}), "miner")
	deny[wp_msg] with input as {"request": req}
}

test_deny_rewriting_a_daemonset_template_in_chutes_as_validator if {
	req := wp_update("DaemonSet", wp_agent("parachutes/other:1", {}), "validator")
	deny[wp_msg] with input as {"request": req}
}

test_allow_rollout_restart_of_the_agent_in_chutes if {
	restarted := {"kubectl.kubernetes.io/restartedAt": "2026-12-05T20:00:00Z"}
	req := wp_update("Deployment", wp_agent("parachutes/chutes-agent:1", restarted), "miner")
	not deny[wp_msg] with input as {"request": req}
}

test_allow_chart_upgrade_by_the_cluster_admin_in_chutes if {
	req := object.union(
		wp_update("Deployment", wp_agent("parachutes/chutes-agent:2", {}), "system:admin"),
		{"userInfo": {"username": "system:admin", "groups": ["system:masters"]}},
	)
	not deny[wp_msg] with input as {"request": req}
}
