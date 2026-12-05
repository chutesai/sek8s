package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# =============================================================================
# CHUTES NAMESPACE: WHAT IS A CHUTE WORKLOAD, AND WHAT IT MAY LOOK LIKE
# =============================================================================
# The chute rules in chutes.rego, the internal attestation port's NetworkPolicy and the log
# shipper all recognise a chute workload by the label chutes/chute=true. This file makes that
# label a property of the workload rather than a choice of its author:
#
#   - a Pod or Job with a container named `chute`, or a container image from the validator
#     registry, must carry the label, and no other workload kind may hold such a container;
#   - on Pod UPDATE the chutes/* labels and the container images may not change;
#   - a chute workload has one fixed shape: the `chute` container plus at most the cache-init
#     init container, with the process, environment, mounts and security fields the chute Job
#     builder sets and nothing else;
#   - a chute workload may not take a name that the pods/log authorizer reserves for system
#     workloads;
#   - no container in the namespace sets `args` unless a system component created it.

# Names the pods/log authorizer treats as system workloads (authz_allowed_log_prefixes in
# src/sek8s/sek8s/config.py; a unit test keeps the two lists equal).
chute_reserved_name_prefixes := ["agent-", "chutes-registry-", "failed-chute-cleanup-"]

# Mount paths of the chute Job builder (chutes-miner api/k8s/util.py build_chute_job).
chute_mount_paths := {"/cache", "/tmp", "/dev/shm"}

cache_init_mount_paths := {"/cache"}

# The uid and gid the chute Job builder runs every container as.
chute_gid := 1000

# Environment variables that change which program `chutes run` resolves to.
chute_forbidden_env := {"PATH", "HOME"}

chute_from_validator_registry(container) if {
	startswith(lower(container.image), concat("", [lower(data.config.validator_registry), "/"]))
}

chute_like_container(container) if container.name == "chute"

chute_like_container(container) if chute_from_validator_registry(container)

# ── pod specs of every pod-creating kind ────────────────────────────────────

chute_pod_spec := input.request.object.spec if {
	input.request.kind.kind == "Pod"
}

chute_pod_spec := input.request.object.spec.template.spec if {
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"]
}

chute_pod_spec := input.request.object.spec.jobTemplate.spec.template.spec if {
	input.request.kind.kind == "CronJob"
}

chute_spec_containers(spec) := [container |
	some field in ["containers", "initContainers", "ephemeralContainers"]
	some container in object.get(spec, field, [])
]

# =============================================================================
# 1. A CHUTE-LIKE CONTAINER MAKES THE WORKLOAD A CHUTE WORKLOAD
# =============================================================================

chute_is_chute_like if {
	input.request.namespace == "chutes"
	input.request.kind.kind in ["Pod", "Job"]
	some container in chutes_workload_all_containers
	chute_like_container(container)
}

deny contains msg if {
	chutes_apply_pod_spec_rules
	chute_is_chute_like
	not chutes_is_chute_workload
	msg := "Chutes namespace: a workload with a container named 'chute' or a validator-registry image must carry the label chutes/chute=true"
}

deny contains msg if {
	chutes_apply_pod_spec_rules
	input.request.namespace == "chutes"
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "CronJob"]
	some container in chute_spec_containers(chute_pod_spec)
	chute_like_container(container)
	msg := sprintf(
		"Chutes namespace: container '%s' belongs in a chute Job; a %s may not run a chute container or a validator-registry image",
		[container.name, input.request.kind.kind],
	)
}

# =============================================================================
# 2. CHUTE IDENTITY AND IMAGES DO NOT CHANGE AFTER CREATION
# =============================================================================
# Pod specs are otherwise immutable, which is why chutes.rego skips Pod UPDATE; labels and
# container images are the exceptions.

chute_pod_labels(obj) := object.get(obj, ["metadata", "labels"], {})

chute_changed_identity_labels contains key if {
	input.request.operation == "UPDATE"
	new := chute_pod_labels(input.request.object)
	old := chute_pod_labels(input.request.oldObject)
	some key in {k | some k, _ in new} | {k | some k, _ in old}
	startswith(key, "chutes/")
	object.get(new, key, null) != object.get(old, key, null)
}

deny contains msg if {
	input.request.operation == "UPDATE"
	input.request.namespace == "chutes"
	input.request.kind.kind == "Pod"
	not helpers.is_system_or_controller_user
	some key in chute_changed_identity_labels
	msg := sprintf("Chutes namespace: pod label '%s' may not change after creation", [key])
}

deny contains msg if {
	input.request.operation == "UPDATE"
	input.request.namespace == "chutes"
	input.request.kind.kind == "Pod"
	not helpers.is_system_or_controller_user
	some field in ["containers", "initContainers"]
	some i, container in object.get(input.request.object.spec, field, [])
	old := object.get(input.request.oldObject.spec, field, [])[i]
	container.image != old.image
	msg := sprintf("Chutes namespace: container '%s' image may not change after creation", [container.name])
}

# =============================================================================
# 3. NO ARGS IN THE NAMESPACE
# =============================================================================
# chutes.rego denies args on chute workloads; an unlabelled pod was outside that rule, and a
# forge-built image has no entrypoint or command of its own, so args would be its whole argv.

deny contains msg if {
	chutes_apply_pod_spec_rules
	input.request.namespace == "chutes"
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	some container in chute_spec_containers(chute_pod_spec)
	container.args
	msg := sprintf("Chutes namespace: container '%s' must not set args", [container.name])
}

# =============================================================================
# 4. THE SHAPE OF A CHUTE WORKLOAD
# =============================================================================

chute_workload_spec := input.request.object.spec if {
	input.request.kind.kind == "Pod"
}

chute_workload_spec := input.request.object.spec.template.spec if {
	input.request.kind.kind == "Job"
}

chute_workload_annotations := object.get(input.request.object.metadata, "annotations", {}) if {
	input.request.kind.kind == "Pod"
}

chute_workload_annotations := object.get(input.request.object.spec.template.metadata, "annotations", {}) if {
	input.request.kind.kind == "Job"
}

chute_workload_name contains name if {
	some field in ["name", "generateName"]
	name := object.get(input.request.object.metadata, field, "")
	name != ""
}

chute_shape_violation contains sprintf("container '%s' is not the chute container", [container.name]) if {
	some container in chutes_workload_containers
	container.name != "chute"
}

chute_shape_violation contains sprintf("init container '%s' is not the cache cleaner", [container.name]) if {
	some container in object.get(chute_workload_spec, "initContainers", [])
	not chutes_is_cache_cleaner_init(container)
}

chute_shape_violation contains "shareProcessNamespace is set" if {
	object.get(chute_workload_spec, "shareProcessNamespace", false) == true
}

chute_shape_violation contains sprintf("container '%s' sets %s", [container.name, env.name]) if {
	some container in chutes_workload_all_containers
	some env in object.get(container, "env", [])
	env.name in chute_forbidden_env
}

chute_shape_violation contains sprintf("container '%s' sets workingDir", [container.name]) if {
	some container in chutes_workload_all_containers
	container.workingDir
}

chute_shape_violation contains sprintf("container '%s' mounts at %s", [container.name, mount.mountPath]) if {
	some container in chutes_workload_containers
	some mount in object.get(container, "volumeMounts", [])
	not mount.mountPath in chute_mount_paths
}

chute_shape_violation contains sprintf("container '%s' mounts at %s", [container.name, mount.mountPath]) if {
	some container in object.get(chute_workload_spec, "initContainers", [])
	some mount in object.get(container, "volumeMounts", [])
	not mount.mountPath in cache_init_mount_paths
}

chute_shape_violation contains sprintf("container '%s' mounts with %s", [container.name, field]) if {
	some container in chutes_workload_all_containers
	some mount in object.get(container, "volumeMounts", [])
	some field in ["subPath", "subPathExpr"]
	object.get(mount, field, "") != ""
}

chute_shape_violation contains sprintf("pod securityContext.%s is not %d", [field, chute_gid]) if {
	some field in ["runAsGroup", "fsGroup"]
	value := object.get(chute_workload_spec, ["securityContext", field], chute_gid)
	value != chute_gid
}

chute_shape_violation contains sprintf("pod securityContext.supplementalGroups holds %v", [gid]) if {
	some gid in object.get(chute_workload_spec, ["securityContext", "supplementalGroups"], [])
	gid != chute_gid
}

chute_shape_violation contains sprintf("pod securityContext.%s is set", [field]) if {
	some field in ["sysctls", "seLinuxOptions", "appArmorProfile", "supplementalGroupsPolicy"]
	object.get(chute_workload_spec, ["securityContext", field], null) != null
}

chute_shape_violation contains sprintf("container '%s' securityContext.runAsGroup is not %d", [container.name, chute_gid]) if {
	some container in chutes_workload_all_containers
	object.get(container, ["securityContext", "runAsGroup"], chute_gid) != chute_gid
}

chute_shape_violation contains sprintf("container '%s' securityContext.%s is set", [container.name, field]) if {
	some container in chutes_workload_all_containers
	some field in ["procMount", "seLinuxOptions", "appArmorProfile"]
	object.get(container, ["securityContext", field], null) != null
}

chute_shape_violation contains sprintf("pod spec sets %s", [field]) if {
	some field in ["hostUsers", "hostAliases"]
	object.get(chute_workload_spec, field, null) != null
}

chute_shape_violation contains sprintf("runtimeClassName is '%s'", [runtime]) if {
	runtime := object.get(chute_workload_spec, "runtimeClassName", "nvidia")
	runtime != "nvidia"
}

chute_shape_violation contains sprintf("annotation '%s' is set", [key]) if {
	some key, _ in chute_workload_annotations
	startswith(key, "container.apparmor.security.beta.kubernetes.io/")
}

chute_shape_violation contains sprintf("name '%s' is reserved for system workloads", [name]) if {
	some name in chute_workload_name
	some prefix in chute_reserved_name_prefixes
	startswith(name, prefix)
}

deny contains msg if {
	chutes_apply_pod_spec_rules
	chutes_is_chute_workload
	some violation in chute_shape_violation
	msg := sprintf("Chutes namespace: chute workload: %s", [violation])
}
