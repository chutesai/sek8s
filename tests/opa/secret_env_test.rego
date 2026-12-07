# OPA tests: pods in the chutes namespace take no Secret or ConfigMap keys through env valueFrom
# and no imagePullSecrets.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.if
import future.keywords.in

senv_secret := {"name": "KEY", "valueFrom": {"secretKeyRef": {"name": "miner-credentials", "key": "seed"}}}

senv_plain := {"name": "MODE", "value": "x"}

senv_field := {"name": "NODE", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}

senv_spec(position, env) := {position: [{"name": "c", "image": "parachutes/chute:1", "env": env}]}

senv_request(kind, object, username, groups) := {"request": {
	"operation": "CREATE",
	"namespace": "chutes",
	"kind": {"kind": kind},
	"object": object,
	"userInfo": {"username": username, "groups": groups},
}}

senv_pod(spec, username) := senv_request("Pod", {"spec": spec}, username, [])

senv_denied(req) if {
	count({m | deny[m]; contains(m, "must not use valueFrom.secretKeyRef")}) > 0 with input as req
}

test_allow_env_without_secret_reference if {
	not senv_denied(senv_pod(senv_spec("containers", [senv_plain, senv_field]), "miner"))
}

test_deny_secret_env_on_container if {
	senv_denied(senv_pod(senv_spec("containers", [senv_plain, senv_secret]), "miner"))
}

test_deny_secret_env_on_init_container if {
	senv_denied(senv_pod(senv_spec("initContainers", [senv_secret]), "miner"))
}

test_deny_secret_env_for_validator_user if {
	senv_denied(senv_pod(senv_spec("containers", [senv_secret]), "validator"))
}

test_deny_secret_env_on_job if {
	object := {"spec": {"template": {"spec": senv_spec("containers", [senv_secret])}}}
	senv_denied(senv_request("Job", object, "miner", []))
}

test_deny_secret_env_on_deployment if {
	object := {"spec": {"template": {"spec": senv_spec("containers", [senv_secret])}}}
	senv_denied(senv_request("Deployment", object, "miner", []))
}

test_deny_secret_env_on_cronjob if {
	object := {"spec": {"jobTemplate": {"spec": {"template": {"spec": senv_spec("containers", [senv_secret])}}}}}
	senv_denied(senv_request("CronJob", object, "miner", []))
}

test_allow_secret_env_for_cluster_admin if {
	object := {"spec": {"template": {"spec": senv_spec("containers", [senv_secret])}}}
	not senv_denied(senv_request("Deployment", object, "system:admin", ["system:masters"]))
}

test_allow_secret_env_for_controller_created_pod if {
	req := senv_pod(senv_spec("containers", [senv_secret]), "system:serviceaccount:kube-system:replicaset-controller")
	not senv_denied(req)
}

test_allow_secret_env_outside_chutes_namespace if {
	req := senv_pod(senv_spec("containers", [senv_secret]), "miner")
	other := object.union(req, {"request": {"namespace": "monitoring"}})
	not senv_denied(other)
}

senv_configmap := {"name": "CFG", "valueFrom": {"configMapKeyRef": {"name": "kube-root-ca.crt", "key": "ca.crt"}}}

senv_configmap_denied(req) if {
	count({m | deny[m]; contains(m, "must not use valueFrom.configMapKeyRef")}) > 0 with input as req
}

senv_pull_secrets_denied(req) if {
	deny["Chutes namespace: imagePullSecrets is not allowed"] with input as req
}

test_deny_configmap_env_on_container if {
	senv_configmap_denied(senv_pod(senv_spec("containers", [senv_plain, senv_configmap]), "miner"))
}

test_deny_configmap_env_on_job if {
	object := {"spec": {"template": {"spec": senv_spec("initContainers", [senv_configmap])}}}
	senv_configmap_denied(senv_request("Job", object, "validator", []))
}

test_deny_configmap_env_on_cronjob if {
	object := {"spec": {"jobTemplate": {"spec": {"template": {"spec": senv_spec("containers", [senv_configmap])}}}}}
	senv_configmap_denied(senv_request("CronJob", object, "miner", []))
}

test_allow_configmap_env_for_controller_created_pod if {
	req := senv_pod(senv_spec("containers", [senv_configmap]), "system:serviceaccount:kube-system:replicaset-controller")
	not senv_configmap_denied(req)
}

test_deny_image_pull_secrets_on_pod if {
	spec := object.union(senv_spec("containers", [senv_plain]), {"imagePullSecrets": [{"name": "miner-credentials"}]})
	senv_pull_secrets_denied(senv_pod(spec, "miner"))
}

test_deny_image_pull_secrets_on_job if {
	spec := object.union(senv_spec("containers", [senv_plain]), {"imagePullSecrets": [{"name": "x"}]})
	senv_pull_secrets_denied(senv_request("Job", {"spec": {"template": {"spec": spec}}}, "validator", []))
}

test_allow_empty_image_pull_secrets if {
	spec := object.union(senv_spec("containers", [senv_plain]), {"imagePullSecrets": []})
	not senv_pull_secrets_denied(senv_pod(spec, "miner"))
}

test_allow_image_pull_secrets_outside_chutes_namespace if {
	spec := object.union(senv_spec("containers", [senv_plain]), {"imagePullSecrets": [{"name": "x"}]})
	req := senv_pod(spec, "miner")
	not senv_pull_secrets_denied(object.union(req, {"request": {"namespace": "monitoring"}}))
}
