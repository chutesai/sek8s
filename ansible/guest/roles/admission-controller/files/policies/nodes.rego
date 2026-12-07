package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

# =============================================================================
# NODE UPDATES BY CLUSTER USERS
# =============================================================================
# The miner control plane labels the node it tracks with chutes/validator and chutes/worker
# (chutes-miner api/server/util.py track_server) and reads them back. A user outside the
# system: identities (the miner and validator users) may change those two labels on a Node
# and nothing else, and may not change its status. Kubelets (system:node:*), k3s and operator
# service accounts are not affected.

node_user_labels := {"chutes/validator", "chutes/worker"}

node_is_cluster_user if {
	not startswith(input.request.userInfo.username, "system:")
	not "system:masters" in object.get(input.request.userInfo, "groups", [])
}

node_fixed_view(obj) := {
	"labels": object.remove(object.get(obj, ["metadata", "labels"], {}), node_user_labels),
	"annotations": object.get(obj, ["metadata", "annotations"], {}),
	"ownerReferences": object.get(obj, ["metadata", "ownerReferences"], []),
	"finalizers": object.get(obj, ["metadata", "finalizers"], []),
	"spec": object.get(obj, "spec", {}),
}

deny contains msg if {
	input.request.kind.kind == "Node"
	input.request.operation == "UPDATE"
	object.get(input.request, "subResource", "") == ""
	node_is_cluster_user
	node_fixed_view(input.request.object) != node_fixed_view(input.request.oldObject)
	msg := "Node: users may change only the labels chutes/validator and chutes/worker"
}

deny contains msg if {
	input.request.kind.kind == "Node"
	input.request.operation in ["CREATE", "DELETE"]
	node_is_cluster_user
	msg := sprintf("Node: users may not %s a Node", [lower(input.request.operation)])
}

deny contains msg if {
	input.request.kind.kind == "Node"
	object.get(input.request, "subResource", "") == "status"
	node_is_cluster_user
	msg := "Node: users may not change a Node's status"
}
