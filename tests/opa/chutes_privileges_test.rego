# OPA tests for container privileges in chutes namespace.
# Every container of a Pod sets allowPrivilegeEscalation: false and drops all capabilities;
# cache-init with the cache-cleaner image keeps the default set less NET_RAW.
# Run locally: make test-opa-policies (or: opa test <policies-dir> tests/opa -v)
package kubernetes.admission

import future.keywords.if
import future.keywords.in

privileges_container(name, image, security_context) := {
	"name": name,
	"image": image,
	"securityContext": security_context,
}

privileges_request(operation, user, containers, init_containers) := {
	"operation": operation,
	"namespace": "chutes",
	"kind": {"kind": "Pod"},
	"object": {
		"metadata": {"labels": {"chutes/chute": "true"}},
		"spec": {
			"securityContext": {"runAsUser": 1000},
			"automountServiceAccountToken": false,
			"containers": containers,
			"initContainers": init_containers,
		},
	},
	"userInfo": {"username": user},
}

privileges_denials(req) := {m |
	some m in deny with input as {"request": req}
	contains(m, "allowPrivilegeEscalation: false")
} | {m |
	some m in deny with input as {"request": req}
	contains(m, "default capabilities")
}

no_privileges := {"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}}

privileges_chute := privileges_container("chute", "registry.example/owner/app:1", no_privileges)

privileges_cache_init := privileges_container(
	"cache-init", "parachutes/cache-cleaner:latest",
	{"runAsUser": 0, "allowPrivilegeEscalation": false, "capabilities": {"drop": ["NET_RAW"]}},
)

test_pod_with_both_fields_on_every_container_is_not_denied if {
	count(privileges_denials(privileges_request("CREATE", "miner", [privileges_chute], [privileges_cache_init]))) == 0
}

test_added_capabilities_are_kept_alongside_the_drop if {
	container := privileges_container("chute", "registry.example/owner/app:1", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["ALL"], "add": ["IPC_LOCK"]},
	})
	count(privileges_denials(privileges_request("CREATE", "miner", [container], []))) == 0
}

test_capability_spellings_are_normalized if {
	container := privileges_container("chute", "registry.example/owner/app:1", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["all"]},
	})
	init := privileges_container("cache-init", "parachutes/cache-cleaner@sha256:abc", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["CAP_NET_RAW"]},
	})
	count(privileges_denials(privileges_request("CREATE", "miner", [container], [init]))) == 0
}

test_container_without_a_security_context_is_denied if {
	container := {"name": "chute", "image": "registry.example/owner/app:1"}
	msgs := privileges_denials(privileges_request("CREATE", "miner", [container], []))
	count(msgs) == 2
}

test_privilege_escalation_left_unset_is_denied if {
	container := privileges_container("chute", "registry.example/owner/app:1", {"capabilities": {"drop": ["ALL"]}})
	msgs := privileges_denials(privileges_request("CREATE", "miner", [container], []))
	msgs == {"Chutes namespace: container 'chute' must set allowPrivilegeEscalation: false"}
}

test_single_dropped_capability_is_denied_for_a_chute_container if {
	container := privileges_container("chute", "registry.example/owner/app:1", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["NET_RAW"]},
	})
	msgs := privileges_denials(privileges_request("CREATE", "miner", [container], []))
	msgs == {"Chutes namespace: container 'chute' must drop its default capabilities"}
}

test_cache_init_name_with_another_image_must_drop_all if {
	init := privileges_container("cache-init", "registry.example/owner/app:1", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["NET_RAW"]},
	})
	msgs := privileges_denials(privileges_request("CREATE", "miner", [privileges_chute], [init]))
	msgs == {"Chutes namespace: container 'cache-init' must drop its default capabilities"}
}

test_cache_init_that_keeps_net_raw_is_denied if {
	init := privileges_container("cache-init", "parachutes/cache-cleaner:latest", {
		"allowPrivilegeEscalation": false,
		"capabilities": {"drop": ["MKNOD"]},
	})
	msgs := privileges_denials(privileges_request("CREATE", "miner", [privileges_chute], [init]))
	msgs == {"Chutes namespace: container 'cache-init' must drop its default capabilities"}
}

test_init_containers_are_checked if {
	init := {"name": "setup", "image": "registry.example/owner/app:1"}
	msgs := privileges_denials(privileges_request("CREATE", "miner", [privileges_chute], [init]))
	count(msgs) == 2
}

test_pods_created_by_a_controller_are_checked if {
	container := {"name": "chute", "image": "registry.example/owner/app:1"}
	user := "system:serviceaccount:kube-system:job-controller"
	count(privileges_denials(privileges_request("CREATE", user, [container], []))) == 2
}

test_pod_update_is_not_checked if {
	container := {"name": "chute", "image": "registry.example/owner/app:1"}
	count(privileges_denials(privileges_request("UPDATE", "miner", [container], []))) == 0
}

test_other_namespaces_are_not_checked if {
	container := {"name": "app", "image": "registry.example/owner/app:1"}
	req := object.union(privileges_request("CREATE", "miner", [container], []), {"namespace": "monitoring"})
	count(privileges_denials(req)) == 0
}
