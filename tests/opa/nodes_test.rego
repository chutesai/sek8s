# OPA tests: the miner and validator users may change only the chutes/validator and
# chutes/worker labels on a Node.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

node_msg := "Node: users may change only the labels chutes/validator and chutes/worker"

node_old := {
	"metadata": {
		"name": "tee-h200-1",
		"labels": {"kubernetes.io/hostname": "tee-h200-1", "chutes/tee": "true", "chutes/external-ip": "203.0.113.5"},
		"annotations": {"k3s.io/node-args": "[]"},
	},
	"spec": {"podCIDR": "10.42.0.0/24"},
}

node_update(new, user) := {
	"operation": "UPDATE",
	"kind": {"group": "", "kind": "Node"},
	"name": "tee-h200-1",
	"object": new,
	"oldObject": node_old,
	"userInfo": {"username": user, "groups": ["system:authenticated"]},
}

node_with_labels(extra) := json.patch(node_old, [{
	"op": "replace",
	"path": "/metadata/labels",
	"value": object.union(node_old.metadata.labels, extra),
}])

node_tracked := node_with_labels({"chutes/validator": "5Fvalidator", "chutes/worker": "true"})

# ── what the control plane does ─────────────────────────────────────────────

test_allow_adding_the_tracking_labels if {
	every user in ["miner", "validator"] {
		not deny[node_msg] with input as {"request": node_update(node_tracked, user)}
	}
}

test_allow_changing_the_validator_label if {
	req := object.union(node_update(node_with_labels({"chutes/validator": "5Fother"}), "miner"), {"oldObject": node_tracked})
	not deny[node_msg] with input as {"request": req}
}

test_allow_an_unchanged_update if {
	not deny[node_msg] with input as {"request": node_update(node_old, "miner")}
}

# ── anything else is refused ────────────────────────────────────────────────

test_deny_changing_another_label if {
	every labels in [{"chutes/tee": "false"}, {"chutes/external-ip": "198.51.100.1"}, {"nvidia.com/gpu.present": "true"}] {
		deny[node_msg] with input as {"request": node_update(node_with_labels(labels), "miner")}
	}
}

test_deny_removing_another_label if {
	new := json.patch(node_old, [{"op": "remove", "path": "/metadata/labels/chutes~1tee"}])
	deny[node_msg] with input as {"request": node_update(new, "validator")}
}

test_deny_changing_spec if {
	every patch in [
		{"op": "add", "path": "/spec/taints", "value": [{"key": "x", "effect": "NoSchedule"}]},
		{"op": "add", "path": "/spec/unschedulable", "value": true},
	] {
		deny[node_msg] with input as {"request": node_update(json.patch(node_tracked, [patch]), "miner")}
	}
}

test_deny_changing_annotations if {
	new := json.patch(node_tracked, [{"op": "add", "path": "/metadata/annotations/x", "value": "y"}])
	deny[node_msg] with input as {"request": node_update(new, "miner")}
}

test_deny_create_and_delete if {
	every op in ["CREATE", "DELETE"] {
		req := object.union(node_update(node_old, "miner"), {"operation": op})
		deny[sprintf("Node: users may not %s a Node", [lower(op)])] with input as {"request": req}
	}
}

# ── system identities are not affected ──────────────────────────────────────

test_allow_system_identities if {
	new := json.patch(node_old, [{"op": "add", "path": "/spec/taints", "value": [{"key": "x", "effect": "NoSchedule"}]}])
	every user in ["system:node:tee-h200-1", "system:serviceaccount:gpu-operator:node-feature-discovery", "system:k3s-supervisor"] {
		not deny[node_msg] with input as {"request": node_update(new, user)}
	}
}

# The k3s cloud controller removes the uninitialized taint and sets the node's addresses.
test_allow_the_k3s_cloud_controller if {
	tainted := json.patch(node_old, [{"op": "add", "path": "/spec/taints", "value": [{"key": "node.cloudprovider.kubernetes.io/uninitialized", "value": "true", "effect": "NoSchedule"}]}])
	req := object.union(node_update(node_old, "k3s-cloud-controller-manager"), {"oldObject": tainted})
	count(deny) == 0 with input as {"request": req}
	count(deny) == 0 with input as {"request": node_status_update("k3s-cloud-controller-manager", ["system:authenticated"])}
}

test_deny_a_user_removing_the_uninitialized_taint if {
	tainted := json.patch(node_old, [{"op": "add", "path": "/spec/taints", "value": [{"key": "node.cloudprovider.kubernetes.io/uninitialized", "value": "true", "effect": "NoSchedule"}]}])
	req := object.union(node_update(node_old, "miner"), {"oldObject": tainted})
	deny[node_msg] with input as {"request": req}
}

test_allow_cluster_admin if {
	req := object.union(node_update(node_with_labels({"chutes/tee": "false"}), "admin"), {"userInfo": {"username": "admin", "groups": ["system:masters"]}})
	not deny[node_msg] with input as {"request": req}
}

# ── status subresource ──────────────────────────────────────────────────────

node_status_update(user, groups) := object.union(node_update(node_old, user), {
	"subResource": "status",
	"resource": {"group": "", "version": "v1", "resource": "nodes"},
	"object": json.patch(node_old, [{"op": "add", "path": "/status", "value": {"conditions": [{"type": "Ready", "status": "False"}]}}]),
	"userInfo": {"username": user, "groups": groups},
})

test_deny_users_changing_node_status if {
	every user in ["miner", "validator"] {
		node_msg_status in deny with input as {"request": node_status_update(user, ["system:authenticated"])}
	}
}

test_allow_the_kubelet_to_change_its_node_status if {
	count(deny) == 0 with input as {"request": node_status_update("system:node:tee-h200-1", ["system:nodes", "system:authenticated"])}
}

node_msg_status := "Node: users may not change a Node's status"
