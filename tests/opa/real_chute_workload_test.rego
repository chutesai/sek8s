# OPA tests: the full chute workload a miner deploys passes every policy, not only one file's.
#
# Built as chutes-miner build_chute_job makes it, and as the validating webhook sees it after the
# mutating webhook: the Job with automountServiceAccountToken false in its template; the Pod the job
# controller creates with its images pinned, the seccomp profile, privilege escalation off and all
# capabilities dropped (IPC_LOCK kept), and the launch token exchanged. The validator registry is
# registry.chutes.ai, as opa-config-data.json.j2 sets it in the guest. Uses the launch token and key
# from cache_jwt_binding_test.rego.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.if
import future.keywords.in

rj_labels := {
	"chutes/chute": "true",
	"chutes/chute-id": "chute-abc",
	"chutes/deployment-id": "dep-1",
	"chutes/config-id": "cfg-1",
	"chutes/version": "v1",
}

rj_limits := {"cpu": "16", "memory": "256Gi", "ephemeral-storage": "100Gi"}

# extra_pod: pod-level fields; hardened: container securityContext fields, as the webhook sets
# them on a new Pod.
rj_spec(chute_image, cache_init_image, token_env, extra_pod, hardened) := object.union(
	{
		"restartPolicy": "Never",
		"terminationGracePeriodSeconds": 30,
		"nodeName": "node-1",
		"runtimeClassName": "nvidia",
		"securityContext": {"runAsUser": 1000, "runAsGroup": 1000},
		"volumes": [
			{"name": "cache", "hostPath": {"path": "/var/snap/cache/chute-abc"}},
			{"name": "raw-cache", "hostPath": {"path": "/var/snap/cache", "type": "DirectoryOrCreate"}},
			{"name": "tmp", "emptyDir": {"sizeLimit": "100Gi"}},
			{"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "16Gi"}},
		],
		"initContainers": [{
			"name": "cache-init",
			"image": cache_init_image,
			"imagePullPolicy": "Always",
			"env": [
				{"name": "CLEANUP_EXCLUDE", "value": "chute-abc"},
				{"name": "HF_HOME", "value": "/cache"},
				{"name": "CIVITAI_HOME", "value": "/cache/civitai"},
				{"name": "CACHE_MAX_AGE_DAYS", "value": "7"},
				{"name": "CACHE_MAX_SIZE_GB", "value": "500"},
				{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"},
			],
			"volumeMounts": [{"name": "raw-cache", "mountPath": "/cache"}],
			"securityContext": object.union({"runAsUser": 1000, "runAsGroup": 1000}, hardened),
		}],
		"containers": [{
			"name": "chute",
			"image": chute_image,
			"imagePullPolicy": "Always",
			"env": array.concat(
				[
					{"name": "NCCL_P2P_DISABLE", "value": "1"},
					{"name": "NVIDIA_VISIBLE_DEVICES", "value": "GPU-4485b1a7-1c2d-4e5f-8a9b-0c1d2e3f4a5b"},
					{"name": "CHUTES_NVIDIA_DEVICES", "value": "GPU-4485b1a7-1c2d-4e5f-8a9b-0c1d2e3f4a5b"},
					{"name": "CHUTES_PORT_PRIMARY", "value": "30000"},
					{"name": "CHUTES_PORT_LOGGING", "value": "30001"},
					{"name": "CHUTES_EXECUTION_CONTEXT", "value": "REMOTE"},
					{"name": "HF_HOME", "value": "/cache"},
					{"name": "CIVITAI_HOME", "value": "/cache/civitai"},
				],
				[token_env],
			),
			"resources": {"requests": rj_limits, "limits": rj_limits},
			"volumeMounts": [
				{"name": "cache", "mountPath": "/cache"},
				{"name": "tmp", "mountPath": "/tmp"},
				{"name": "shm", "mountPath": "/dev/shm"},
			],
			"securityContext": object.union({"capabilities": {"add": ["IPC_LOCK"]}}, rj_hardened_caps(hardened)),
			"command": ["chutes", "run", "app:chute", "--port", "8000"],
			"ports": [{"containerPort": 8000}],
			"readinessProbe": {"exec": {"command": ["/bin/sh", "-c", "curl -f http://127.0.0.1:8000/_alive || exit 1"]}, "initialDelaySeconds": 15, "periodSeconds": 15},
		}],
	},
	extra_pod,
)

# The chute container keeps IPC_LOCK among its capabilities when the webhook drops the rest.
rj_hardened_caps(hardened) := {} if count(hardened) == 0

rj_hardened_caps(hardened) := {
	"allowPrivilegeEscalation": false,
	"capabilities": {"add": ["IPC_LOCK"], "drop": ["ALL"]},
} if {
	count(hardened) > 0
}

rj_job := {
	"operation": "CREATE", "namespace": "chutes", "kind": {"kind": "Job", "group": "batch"},
	"userInfo": {"username": "miner"},
	"object": {
		"metadata": {"name": "chute-dep-1", "labels": rj_labels},
		"spec": {"backoffLimit": 0, "template": {
			"metadata": {"labels": rj_labels, "annotations": {"prometheus.io/scrape": "true"}},
			"spec": rj_spec(
				"registry.chutes.ai/user/chute:1",
				"parachutes/cache-cleaner:0.3.0",
				{"name": "CHUTES_LAUNCH_JWT", "value": jwt_valid_abc},
				{"automountServiceAccountToken": false},
				{},
			),
		}},
	},
}

rj_pod := {
	"operation": "CREATE", "namespace": "chutes", "kind": {"kind": "Pod", "group": ""},
	"userInfo": {"username": "system:serviceaccount:kube-system:job-controller"},
	"object": {
		"metadata": {
			"name": "chute-dep-1-x",
			"labels": object.union(rj_labels, {"job-name": "chute-dep-1", "batch.kubernetes.io/job-name": "chute-dep-1"}),
			"annotations": {"prometheus.io/scrape": "true", "chutes.ai/launch-token": jwt_valid_abc},
			"ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "name": "chute-dep-1", "uid": "u", "controller": true}],
		},
		"spec": rj_spec(
			jwt_pinned,
			concat("", ["parachutes/cache-cleaner@", jwt_digest_b]),
			{"name": "CHUTES_LAUNCH_JWT", "valueFrom": {"secretKeyRef": {"name": "chute-launch-cfg-1", "key": "token"}}},
			{
				"automountServiceAccountToken": false,
				"securityContext": {
					"runAsUser": 1000,
					"runAsGroup": 1000,
					"seccompProfile": {"type": "Localhost", "localhostProfile": "user-workload.json"},
				},
			},
			{"allowPrivilegeEscalation": false, "capabilities": {"drop": ["ALL"]}},
		),
	},
}

rj_denials(req) := denials if {
	denials := {m | some m in deny} with input as {"request": req, "launch_token_public_key": jwt_public_key}
		with data.config.validator_registry as "registry.chutes.ai"
		with time.now_ns as jwt_now
}

test_the_real_chute_job_passes_every_policy if {
	count(rj_denials(rj_job)) == 0
}

test_the_real_chute_pod_passes_every_policy if {
	count(rj_denials(rj_pod)) == 0
}

# A control, so the two tests above cannot pass by evaluating nothing.
test_the_real_chute_pod_without_its_launch_token_is_refused if {
	pod := json.remove(rj_pod, ["object/metadata/annotations/chutes.ai~1launch-token"])
	not pod.object.metadata.annotations["chutes.ai/launch-token"]
	count(rj_denials(pod)) > 0
}
