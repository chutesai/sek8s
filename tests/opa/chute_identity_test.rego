# OPA tests: what makes a workload a chute workload, and the one shape it may take.
#
# The baseline mirrors chutes-miner build_chute_job (as the mutating webhook leaves it), so
# every rule here is checked against what a real chute deploy sends.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

ci_image := "testvalidator.localregistry.chutes.ai:30500/user/chute@sha256:aaaa"

ci_labels := {
	"chutes/chute": "true",
	"chutes/config-id": "cfg-1",
	"chutes/deployment-id": "dep-1",
	"chutes/chute-id": "chute-1",
	"chutes/version": "v1",
}

ci_gpu_a := "GPU-4485b1a7-1c2d-4e5f-8a9b-0c1d2e3f4a5b"

ci_gpu_b := "GPU-814d11b4-6a7b-4c8d-9e0f-1a2b3c4d5e6f"

ci_chute := {
	"name": "chute",
	"image": ci_image,
	"command": ["chutes", "run", "app:chute", "--port", "8000"],
	"env": [
		{"name": "HF_HOME", "value": "/cache"},
		{"name": "CHUTES_EXECUTION_CONTEXT", "value": "REMOTE"},
		{"name": "NVIDIA_VISIBLE_DEVICES", "value": concat(",", [ci_gpu_a, ci_gpu_b])},
	],
	"volumeMounts": [
		{"name": "cache", "mountPath": "/cache"},
		{"name": "tmp", "mountPath": "/tmp"},
		{"name": "shm", "mountPath": "/dev/shm"},
	],
	"securityContext": {"capabilities": {"add": ["IPC_LOCK"], "drop": ["ALL"]}, "allowPrivilegeEscalation": false},
}

ci_cache_init := {
	"name": "cache-init",
	"image": "parachutes/cache-cleaner:latest",
	"env": [{"name": "HF_HOME", "value": "/cache"}, {"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}],
	"volumeMounts": [{"name": "raw-cache", "mountPath": "/cache"}],
	"securityContext": {"runAsUser": 1000, "runAsGroup": 1000, "capabilities": {"drop": ["ALL"]}, "allowPrivilegeEscalation": false},
}

ci_spec := {
	"restartPolicy": "Never",
	"nodeName": "node-1",
	"runtimeClassName": "nvidia",
	"automountServiceAccountToken": false,
	"securityContext": {"runAsUser": 1000, "runAsGroup": 1000},
	"volumes": [
		{"name": "cache", "hostPath": {"path": "/var/snap/cache/chute-1"}},
		{"name": "raw-cache", "hostPath": {"path": "/var/snap/cache", "type": "DirectoryOrCreate"}},
		{"name": "tmp", "emptyDir": {"sizeLimit": "10Gi"}},
		{"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "16Gi"}},
	],
	"initContainers": [ci_cache_init],
	"containers": [ci_chute],
}

ci_job(spec, labels, name) := {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": "Job"},
	"object": {
		"metadata": {"name": name, "labels": labels},
		"spec": {"template": {
			"metadata": {"labels": labels, "annotations": {"prometheus.io/scrape": "true"}},
			"spec": spec,
		}},
	},
	"userInfo": {"username": "miner"},
}

ci_pod(spec, labels, name, user) := {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": "Pod"},
	"object": {"metadata": {"name": name, "labels": labels}, "spec": spec},
	"userInfo": {"username": user},
}

ci_with(extra) := object.union(ci_spec, extra)

ci_with_chute(extra) := ci_with({"containers": [object.union(ci_chute, extra)]})

ci_with_cache_init(extra) := ci_with({"initContainers": [object.union(ci_cache_init, extra)]})

# Messages from this policy file only.
ci_ours(m) if startswith(m, "Chutes namespace: chute workload:")

ci_ours(m) if contains(m, "must carry the label chutes/chute=true")

ci_ours(m) if contains(m, "may not run here; chute workloads are Jobs")

ci_denies(req) := result if {
	result := {m | deny[m]; ci_ours(m)} with input as {"request": req}
}

ci_denied_with(req, fragment) if {
	some m in ci_denies(req)
	contains(m, fragment)
}

# ── the real chute workload passes ──────────────────────────────────────────

test_real_chute_job_is_admitted if {
	count(ci_denies(ci_job(ci_spec, ci_labels, "chute-dep-1"))) == 0
}

test_real_chute_pod_created_by_the_job_controller_is_admitted if {
	labels := object.union(ci_labels, {"job-name": "chute-dep-1", "batch.kubernetes.io/job-name": "chute-dep-1"})
	req := ci_pod(ci_spec, labels, "chute-dep-1-x7k2p", "system:serviceaccount:kube-system:job-controller")
	count(ci_denies(req)) == 0
}

test_chute_without_cache_init_is_admitted if {
	count(ci_denies(ci_job(ci_with({"initContainers": []}), ci_labels, "chute-dep-1"))) == 0
}

test_unset_group_fields_are_admitted if {
	spec := ci_with({"securityContext": {"runAsUser": 1000}, "runtimeClassName": null})
	count(ci_denies(ci_job(object.remove(spec, ["runtimeClassName"]), ci_labels, "chute-dep-1"))) == 0
}

# ── every Pod and Job in the namespace is a labelled chute workload ────────

test_deny_unlabelled_pod_with_a_container_named_chute if {
	req := ci_pod({"containers": [{"name": "chute", "image": "parachutes/x:1"}]}, {"app": "x"}, "p", "miner")
	ci_denied_with(req, "a Pod must carry the label chutes/chute=true")
}

test_deny_unlabelled_pod_with_a_validator_registry_image if {
	req := ci_pod({"containers": [{"name": "main", "image": ci_image}]}, {}, "p", "validator")
	ci_denied_with(req, "a Pod must carry the label chutes/chute=true")
}

test_deny_unlabelled_pod_with_any_other_image if {
	req := ci_pod({"containers": [{"name": "agent", "image": "parachutes/chutes-agent:1"}]}, {"app": "agent"}, "agent-1", "miner")
	ci_denied_with(req, "a Pod must carry the label chutes/chute=true")
}

test_deny_unlabelled_job if {
	ci_denied_with(ci_job(ci_spec, {"chutes/config-id": "cfg-1"}, "chute-dep-1"), "a Job must carry the label")
}

test_deny_chute_label_set_to_another_value if {
	ci_denied_with(ci_job(ci_spec, object.union(ci_labels, {"chutes/chute": "false"}), "c"), "a Job must carry the label")
}

test_deny_unlabelled_pod_created_by_a_controller if {
	req := ci_pod(ci_spec, {"app": "x"}, "agent-5d9c-abcde", "system:serviceaccount:kube-system:replicaset-controller")
	ci_denied_with(req, "a Pod must carry the label")
}

test_deny_unlabelled_pod_created_by_the_cluster_admin if {
	req := object.union(
		ci_pod({"containers": [{"name": "x", "image": "parachutes/x:1"}]}, {}, "p", "system:admin"),
		{"userInfo": {"username": "system:admin", "groups": ["system:masters"]}},
	)
	ci_denied_with(req, "a Pod must carry the label")
}

test_deny_other_workload_kinds if {
	every kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"] {
		req := {
			"operation": "CREATE",
			"namespace": "chutes",
			"kind": {"kind": kind},
			"object": {"spec": {"template": {"metadata": {"labels": ci_labels}, "spec": ci_spec}}},
			"userInfo": {"username": "system:admin", "groups": ["system:masters"]},
		}
		ci_denied_with(req, sprintf("a %s may not run here", [kind]))
	}
}

test_deny_a_cronjob if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "CronJob"},
		"object": {"spec": {"jobTemplate": {"spec": {"template": {"spec": ci_spec}}}}},
		"userInfo": {"username": "miner"},
	}
	ci_denied_with(req, "a CronJob may not run here")
}

test_allow_unlabelled_pod_update if {
	# Pod specs are immutable; an UPDATE (finalizer removal, status) is not a new workload.
	req := object.union(ci_pod({"containers": [{"name": "x", "image": "i"}]}, {}, "p", "miner"), {"operation": "UPDATE"})
	count(ci_denies(req)) == 0
}

test_rules_apply_only_in_the_chutes_namespace if {
	every ns in ["chutes-system", "monitoring"] {
		req := object.union(ci_pod({"containers": [{"name": "agent", "image": "i"}]}, {}, "p", "miner"), {"namespace": ns})
		count(ci_denies(req)) == 0
	}
}

# ── the shape: each departure from the real spec is denied ──────────────────

ci_shape_cases := [
	{"spec": ci_with({"containers": [ci_chute, {"name": "sidecar", "image": ci_image}]}), "fragment": "container 'sidecar' is not the chute container"},
	{"spec": ci_with({"initContainers": [ci_cache_init, {"name": "setup", "image": ci_image}]}), "fragment": "init container 'setup' is not the cache cleaner"},
	{"spec": ci_with({"initContainers": [object.union(ci_cache_init, {"image": ci_image})]}), "fragment": "init container 'cache-init' is not the cache cleaner"},
	{"spec": ci_with({"shareProcessNamespace": true}), "fragment": "shareProcessNamespace is set"},
	{"spec": ci_with_chute({"env": [{"name": "PATH", "value": "/cache/bin:/usr/bin"}]}), "fragment": "container 'chute' sets PATH"},
	{"spec": ci_with_chute({"env": [{"name": "HOME", "value": "/cache"}]}), "fragment": "container 'chute' sets HOME"},
	{"spec": ci_with_cache_init({"env": [{"name": "PATH", "value": "/x"}]}), "fragment": "container 'cache-init' sets PATH"},
	{"spec": ci_with_cache_init({"env": [{"name": "HF_HOME", "value": "/cache"}]}), "fragment": "init container 'cache-init' does not set NVIDIA_VISIBLE_DEVICES to void"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "GPU-1"}]}), "fragment": "init container 'cache-init' does not set NVIDIA_VISIBLE_DEVICES to void"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "all"}]}), "fragment": "init container 'cache-init' does not set NVIDIA_VISIBLE_DEVICES to void"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}, {"name": "NVIDIA_VISIBLE_DEVICES", "value": "all"}]}), "fragment": "init container 'cache-init' does not set NVIDIA_VISIBLE_DEVICES to void"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}]}), "fragment": "init container 'cache-init' does not set NVIDIA_VISIBLE_DEVICES to void"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}, {"name": "CUDA_VISIBLE_DEVICES", "value": "0"}]}), "fragment": "init container 'cache-init' sets CUDA_VISIBLE_DEVICES"},
	{"spec": ci_with_cache_init({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}, {"name": "CHUTES_NVIDIA_DEVICES", "value": "GPU-1"}]}), "fragment": "init container 'cache-init' sets CHUTES_NVIDIA_DEVICES"},
	{"spec": ci_with_chute({"env": [{"name": "HF_HOME", "value": "/cache"}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "all"}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "0,1"}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": ""}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": concat(",", [ci_gpu_a, "all"])}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "value": ci_gpu_a}, {"name": "NVIDIA_VISIBLE_DEVICES", "value": ci_gpu_b}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"env": [{"name": "NVIDIA_VISIBLE_DEVICES", "valueFrom": {"fieldRef": {"fieldPath": "metadata.name"}}}]}), "fragment": "container 'chute' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs"},
	{"spec": ci_with_chute({"workingDir": "/cache"}), "fragment": "container 'chute' sets workingDir"},
	{"spec": ci_with_chute({"volumeMounts": [{"name": "tmp", "mountPath": "/usr/local/lib/python3.12/site-packages/chutes"}]}), "fragment": "mounts at /usr/local/lib/python3.12/site-packages/chutes"},
	{"spec": ci_with_chute({"volumeMounts": [{"name": "cache", "mountPath": "/cache", "subPath": "bin"}]}), "fragment": "container 'chute' mounts with subPath"},
	{"spec": ci_with_chute({"volumeMounts": [{"name": "cache", "mountPath": "/cache", "subPathExpr": "$(X)"}]}), "fragment": "mounts with subPathExpr"},
	{"spec": ci_with_cache_init({"volumeMounts": [{"name": "raw-cache", "mountPath": "/etc"}]}), "fragment": "container 'cache-init' mounts at /etc"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "runAsGroup": 0}}), "fragment": "pod securityContext.runAsGroup is not 1000"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "fsGroup": 987}}), "fragment": "pod securityContext.fsGroup is not 1000"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "supplementalGroups": [1000, 987]}}), "fragment": "supplementalGroups holds 987"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "sysctls": [{"name": "net.ipv4.ip_unprivileged_port_start", "value": "0"}]}}), "fragment": "pod securityContext.sysctls is set"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "appArmorProfile": {"type": "Unconfined"}}}), "fragment": "pod securityContext.appArmorProfile is set"},
	{"spec": ci_with({"securityContext": {"runAsUser": 1000, "seLinuxOptions": {"level": "s0"}}}), "fragment": "pod securityContext.seLinuxOptions is set"},
	{"spec": ci_with_chute({"securityContext": {"procMount": "Unmasked"}}), "fragment": "container 'chute' securityContext.procMount is set"},
	{"spec": ci_with_chute({"securityContext": {"appArmorProfile": {"type": "Unconfined"}}}), "fragment": "container 'chute' securityContext.appArmorProfile is set"},
	{"spec": ci_with_chute({"securityContext": {"runAsGroup": 0}}), "fragment": "container 'chute' securityContext.runAsGroup is not 1000"},
	{"spec": ci_with({"securityContext": {"runAsUser": 999, "runAsGroup": 1000}}), "fragment": "pod securityContext.runAsUser is not 1000"},
	{"spec": json.remove(ci_spec, ["securityContext/runAsGroup"]), "fragment": "pod securityContext.runAsGroup is not 1000"},
	{"spec": ci_with_chute({"securityContext": {"runAsUser": 994}}), "fragment": "container 'chute' securityContext.runAsUser is not 1000"},
	{"spec": ci_with_cache_init({"securityContext": {"runAsUser": 0, "runAsGroup": 1000}}), "fragment": "container 'cache-init' securityContext.runAsUser is not 1000"},
	{"spec": ci_with_chute({"terminationMessagePolicy": "FallbackToLogsOnError"}), "fragment": "container 'chute' terminationMessagePolicy is 'FallbackToLogsOnError'"},
	{"spec": ci_with_cache_init({"terminationMessagePolicy": "FallbackToLogsOnError"}), "fragment": "container 'cache-init' terminationMessagePolicy is 'FallbackToLogsOnError'"},
	{"spec": ci_with_chute({"terminationMessagePath": "/usr/local/bin/chutes"}), "fragment": "container 'chute' terminationMessagePath is '/usr/local/bin/chutes'"},
	{"spec": ci_with_cache_init({"terminationMessagePath": "/etc/passwd"}), "fragment": "container 'cache-init' terminationMessagePath is '/etc/passwd'"},
	{"spec": ci_with_chute({"readinessProbe": {"httpGet": {"port": 6443, "host": "127.0.0.1"}}}), "fragment": "container 'chute' readinessProbe sets httpGet.host"},
	{"spec": ci_with_chute({"livenessProbe": {"httpGet": {"port": 8000, "httpHeaders": [{"name": "Host", "value": "x"}]}}}), "fragment": "container 'chute' livenessProbe sets httpGet.httpHeaders"},
	{"spec": ci_with_cache_init({"startupProbe": {"tcpSocket": {"port": 10250, "host": "10.43.0.1"}}}), "fragment": "container 'cache-init' startupProbe sets tcpSocket.host"},
	{"spec": ci_with({"hostUsers": false}), "fragment": "pod spec sets hostUsers"},
	{"spec": ci_with({"hostAliases": [{"ip": "10.0.0.1", "hostnames": ["api.chutes.ai"]}]}), "fragment": "pod spec sets hostAliases"},
	{"spec": ci_with({"runtimeClassName": "runc"}), "fragment": "runtimeClassName is 'runc'"},
	{"spec": ci_with_chute({"resources": {"limits": {"nvidia.com/gpu": "1"}}}), "fragment": "container 'chute' requests nvidia.com/gpu"},
	{"spec": ci_with_chute({"resources": {"requests": {"nvidia.com/gpu": "1"}}}), "fragment": "container 'chute' requests nvidia.com/gpu"},
	{"spec": ci_with_cache_init({"resources": {"limits": {"nvidia.com/mig-1g.10gb": "1"}}}), "fragment": "container 'cache-init' requests nvidia.com/mig-1g.10gb"},
	{"spec": ci_with({"priorityClassName": "system-node-critical"}), "fragment": "pod spec sets priorityClassName"},
	{"spec": ci_with({"dnsConfig": {"nameservers": ["203.0.113.53"]}}), "fragment": "pod spec sets dnsConfig"},
	{"spec": ci_with({"dnsPolicy": "None"}), "fragment": "dnsPolicy is 'None'"},
	{"spec": ci_with({"dnsPolicy": "Default"}), "fragment": "dnsPolicy is 'Default'"},
	{"spec": ci_with({"tolerations": [{"operator": "Exists"}]}), "fragment": "toleration '' is set"},
	{"spec": ci_with({"tolerations": [{"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}]}), "fragment": "toleration 'nvidia.com/gpu' is set"},
	{"spec": ci_with({"tolerations": [{"key": "node.kubernetes.io/not-ready", "operator": "Exists", "effect": "NoSchedule"}]}), "fragment": "toleration 'node.kubernetes.io/not-ready' is set"},
]

# What the API server adds or defaults before admission is accepted.
test_admission_defaults_are_admitted if {
	defaults := {"terminationMessagePolicy": "File", "terminationMessagePath": "/dev/termination-log"}
	spec := ci_with({
		"containers": [object.union(ci_chute, defaults)],
		"initContainers": [object.union(ci_cache_init, defaults)],
		"dnsPolicy": "ClusterFirst",
		"tolerations": [
			{"key": "node.kubernetes.io/not-ready", "operator": "Exists", "effect": "NoExecute", "tolerationSeconds": 300},
			{"key": "node.kubernetes.io/unreachable", "operator": "Exists", "effect": "NoExecute", "tolerationSeconds": 300},
		],
	})
	count(ci_denies(ci_pod(spec, ci_labels, "chute-dep-1-x", "system:serviceaccount:kube-system:job-controller"))) == 0
}

test_each_shape_departure_is_denied_on_a_job if {
	every case in ci_shape_cases {
		ci_denied_with(ci_job(case.spec, ci_labels, "chute-dep-1"), case.fragment)
	}
}

test_each_shape_departure_is_denied_on_a_pod if {
	every case in ci_shape_cases {
		ci_denied_with(ci_pod(case.spec, ci_labels, "chute-dep-1-x", "miner"), case.fragment)
	}
}

test_deny_legacy_apparmor_annotation if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "Pod"},
		"object": {
			"metadata": {
				"name": "c",
				"labels": ci_labels,
				"annotations": {"container.apparmor.security.beta.kubernetes.io/chute": "unconfined"},
			},
			"spec": ci_spec,
		},
		"userInfo": {"username": "miner"},
	}
	ci_denied_with(req, "annotation 'container.apparmor.security.beta.kubernetes.io/chute' is set")
}

# ── Pod UPDATE: identity labels and images are fixed ────────────────────────

ci_update(new_labels, new_image, user) := {
	"operation": "UPDATE",
	"namespace": "chutes",
	"kind": {"kind": "Pod"},
	"oldObject": {"metadata": {"name": "c", "labels": {"app": "x"}}, "spec": {"containers": [{"name": "chute", "image": ci_image}]}},
	"object": {"metadata": {"name": "c", "labels": new_labels, "finalizers": ["f"]}, "spec": {"containers": [{"name": "chute", "image": new_image}]}},
	"userInfo": {"username": user},
}

ci_update_denied(req, fragment) if {
	denied := {m | deny[m]} with input as {"request": req}
	some m in denied
	contains(m, fragment)
}

test_deny_adding_the_chute_label_after_creation if {
	req := ci_update({"app": "x", "chutes/chute": "true"}, ci_image, "miner")
	ci_update_denied(req, "pod label 'chutes/chute' may not change")
}

test_deny_removing_a_chute_label_after_creation if {
	req := json.patch(ci_update({}, ci_image, "validator"), [
		{"op": "add", "path": "/oldObject/metadata/labels", "value": ci_labels},
		{"op": "add", "path": "/object/metadata/labels", "value": object.remove(ci_labels, ["chutes/config-id"])},
	])
	ci_update_denied(req, "pod label 'chutes/config-id' may not change")
}

test_deny_changing_an_image_after_creation if {
	ci_update_denied(ci_update({"app": "x"}, "parachutes/other:1", "miner"), "container 'chute' image may not change")
}

test_allow_update_that_changes_neither if {
	req := ci_update({"app": "x"}, ci_image, "miner")
	count({m | deny[m]; contains(m, "may not change")}) == 0 with input as {"request": req}
}

test_allow_label_change_by_a_system_controller if {
	req := ci_update({"app": "x", "chutes/chute": "true"}, ci_image, "system:serviceaccount:kube-system:job-controller")
	count({m | deny[m]; contains(m, "may not change")}) == 0 with input as {"request": req}
}

test_allow_non_identity_label_change if {
	req := ci_update({"app": "y"}, ci_image, "miner")
	count({m | deny[m]; contains(m, "may not change")}) == 0 with input as {"request": req}
}
