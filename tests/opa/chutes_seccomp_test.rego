# OPA tests for the seccomp profile in chutes namespace.
# Every chutes Pod runs under Localhost user-workload.json (set by the mutating webhook); no other
# profile is accepted at pod or container level, in a Pod or a pod template.
# Run locally: make test-opa-policies (or: opa test <policies-dir> tests/opa -v)
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

sc_profile := {"type": "Localhost", "localhostProfile": "user-workload.json"}

sc_pod(pod_sc, container_sc) := {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": "Pod"},
	"object": {
		"metadata": {"labels": {"chutes/chute": "true"}},
		"spec": {
			"securityContext": object.union({"runAsUser": 1000}, pod_sc),
			"automountServiceAccountToken": false,
			"containers": [object.union({"name": "chute", "image": "busybox"}, {"securityContext": container_sc})],
		},
	},
	"userInfo": {"username": "system:serviceaccount:kube-system:job-controller"},
}

sc_job(pod_sc, container_sc) := {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": "Job"},
	"object": {"spec": {"template": {
		"metadata": {"labels": {"chutes/chute": "true"}},
		"spec": {
			"securityContext": object.union({"runAsUser": 1000}, pod_sc),
			"containers": [{"name": "chute", "image": "busybox", "securityContext": container_sc}],
		},
	}}},
	"userInfo": {"username": "miner"},
}

sc_denies(req) := result if {
	result := {m | deny[m]; contains(m, "seccompProfile")} with input as {"request": req}
}

others := [
	{"type": "Unconfined"},
	{"type": "RuntimeDefault"},
	{"type": "Localhost", "localhostProfile": "other.json"},
]

# ── Pods ─────────────────────────────────────────────────────────────────────

test_allow_pod_with_the_profile if {
	count(sc_denies(sc_pod({"seccompProfile": sc_profile}, {}))) == 0
}

test_allow_container_repeating_the_profile if {
	count(sc_denies(sc_pod({"seccompProfile": sc_profile}, {"seccompProfile": sc_profile}))) == 0
}

test_deny_pod_without_a_profile if {
	sc_denies(sc_pod({}, {}))["Chutes namespace: pod securityContext.seccompProfile must be Localhost user-workload.json"]
}

test_deny_pod_with_another_profile if {
	every profile in others {
		count(sc_denies(sc_pod({"seccompProfile": profile}, {}))) > 0
	}
}

test_deny_container_with_another_profile if {
	every profile in others {
		sc_denies(sc_pod({"seccompProfile": sc_profile}, {"seccompProfile": profile}))["Chutes namespace: container 'chute' securityContext.seccompProfile may only be Localhost user-workload.json"]
	}
}

test_deny_init_container_with_another_profile if {
	req := json.patch(sc_pod({"seccompProfile": sc_profile}, {}), [{
		"op": "add",
		"path": "/object/spec/initContainers",
		"value": [{"name": "cache-init", "image": "parachutes/cache-cleaner:1", "securityContext": {"seccompProfile": {"type": "Unconfined"}}}],
	}])
	sc_denies(req)["Chutes namespace: container 'cache-init' securityContext.seccompProfile may only be Localhost user-workload.json"]
}

# ── pod templates (the Pod they create gets the profile from the webhook) ────

test_allow_job_template_without_a_profile if {
	count(sc_denies(sc_job({}, {}))) == 0
}

test_allow_job_template_with_the_profile if {
	count(sc_denies(sc_job({"seccompProfile": sc_profile}, {"seccompProfile": sc_profile}))) == 0
}

test_deny_job_template_with_another_profile if {
	every profile in others {
		count(sc_denies(sc_job({"seccompProfile": profile}, {}))) > 0
		count(sc_denies(sc_job({}, {"seccompProfile": profile}))) > 0
	}
}

# ── outside chutes namespace ─────────────────────────────────────────────────

test_allow_any_profile_in_a_system_namespace if {
	req := object.union(sc_pod({"seccompProfile": {"type": "Unconfined"}}, {}), {"namespace": "monitoring"})
	count(sc_denies(req)) == 0
}

test_pod_update_is_not_checked if {
	req := object.union(sc_pod({}, {}), {"operation": "UPDATE"})
	count(sc_denies(req)) == 0
}
