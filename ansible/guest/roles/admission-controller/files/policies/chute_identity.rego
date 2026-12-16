package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# =============================================================================
# CHUTES NAMESPACE: CHUTE WORKLOADS ONLY, IN ONE SHAPE
# =============================================================================
# The chutes namespace holds chute workloads and nothing else; the Chutes chart's system
# workloads run in chutes-system. The chute rules in chutes.rego, the internal attestation
# port's NetworkPolicy and the log shipper recognise a chute workload by the label
# chutes/chute=true, and this file makes that label hold for everything in the namespace:
#
#   - every Pod and Job carries the label, and no other workload kind is created here;
#   - on Pod UPDATE the chutes/* labels and the container images may not change;
#   - a chute workload has one fixed shape: the `chute` container plus at most the cache-init
#     init container, with the process, environment, mounts and security fields the chute Job
#     builder sets and nothing else;
#   - no container in the namespace sets `args` unless a system component created it.

# Mount paths of the chute Job builder (chutes-miner api/k8s/util.py build_chute_job).
chute_mount_paths := {"/cache", "/tmp", "/dev/shm"}

cache_init_mount_paths := {"/cache"}

# The uid and gid the chute Job builder runs every container as.
chute_uid := 1000

chute_gid := 1000

# Environment variables that change which program `chutes run` resolves to.
chute_forbidden_env := {"PATH", "HOME"}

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
# 1. EVERY POD AND JOB IS A CHUTE WORKLOAD
# =============================================================================
# Applies to every user: the job controller copies the Job template's labels onto its Pods.

deny contains msg if {
	chutes_apply_pod_spec_rules
	input.request.namespace == "chutes"
	input.request.kind.kind in ["Pod", "Job"]
	not chutes_is_chute_workload
	msg := sprintf("Chutes namespace: a %s must carry the label chutes/chute=true", [input.request.kind.kind])
}

deny contains msg if {
	chutes_apply_pod_spec_rules
	input.request.namespace == "chutes"
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "CronJob"]
	msg := sprintf("Chutes namespace: a %s may not run here; chute workloads are Jobs", [input.request.kind.kind])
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
	some key in ({k | some k, _ in new} | {k | some k, _ in old})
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
# Covers every pod-creating kind, including those section 1 refuses: a forge-built image has no
# entrypoint or command of its own, so args would be its whole argv.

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

# The NVIDIA runtime gives every container of the pod the GPUs its environment names, its image's
# included. cache-init needs none: it names "void", which also overrides the image.
chute_init_gpu_env := {"CUDA_VISIBLE_DEVICES", "CHUTES_NVIDIA_DEVICES"}

chute_init_without_gpus(container) if {
	entries := [env | some env in object.get(container, "env", []); env.name == "NVIDIA_VISIBLE_DEVICES"]
	entries == [{"name": "NVIDIA_VISIBLE_DEVICES", "value": "void"}]
}

chute_shape_violation contains sprintf("init container '%s' does not set NVIDIA_VISIBLE_DEVICES to void", [container.name]) if {
	some container in object.get(chute_workload_spec, "initContainers", [])
	not chute_init_without_gpus(container)
}

chute_shape_violation contains sprintf("init container '%s' sets %s", [container.name, env.name]) if {
	some container in object.get(chute_workload_spec, "initContainers", [])
	some env in object.get(container, "env", [])
	env.name in chute_init_gpu_env
}

# The chute container names its GPUs itself, so the admission GPU check sees them; left out, the
# image's environment could name GPUs the check never sees.
chute_gpu_list_pattern := `^\s*GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\s*(,\s*GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\s*)*$`

chute_names_its_gpus(container) if {
	entries := [env | some env in object.get(container, "env", []); env.name == "NVIDIA_VISIBLE_DEVICES"]
	count(entries) == 1
	not "valueFrom" in object.keys(entries[0])
	regex.match(chute_gpu_list_pattern, object.get(entries[0], "value", ""))
}

chute_shape_violation contains sprintf("container '%s' does not set NVIDIA_VISIBLE_DEVICES to a list of GPU UUIDs", [container.name]) if {
	some container in chutes_workload_containers
	container.name == "chute"
	not chute_names_its_gpus(container)
}

# A chute's GPUs are the ones NVIDIA_VISIBLE_DEVICES names, which the admission controller checks
# no other chute holds. A device-plugin allocation would add GPUs outside that check.
chute_shape_violation contains sprintf("container '%s' requests %s", [container.name, resource]) if {
	some container in chutes_workload_all_containers
	some field in ["limits", "requests"]
	some resource, _ in object.get(container, ["resources", field], {})
	startswith(resource, "nvidia.com/")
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

chute_shape_violation contains sprintf("pod securityContext.runAsUser is not %d", [chute_uid]) if {
	object.get(chute_workload_spec, ["securityContext", "runAsUser"], null) != chute_uid
}

chute_shape_violation contains sprintf("container '%s' securityContext.runAsUser is not %d", [container.name, chute_uid]) if {
	some container in chutes_workload_all_containers
	object.get(container, ["securityContext", "runAsUser"], chute_uid) != chute_uid
}

# runAsGroup is required at pod level, so the image's /etc/passwd never picks the primary group.
chute_shape_violation contains sprintf("pod securityContext.runAsGroup is not %d", [chute_gid]) if {
	object.get(chute_workload_spec, ["securityContext", "runAsGroup"], null) != chute_gid
}

chute_shape_violation contains sprintf("pod securityContext.fsGroup is not %d", [chute_gid]) if {
	object.get(chute_workload_spec, ["securityContext", "fsGroup"], chute_gid) != chute_gid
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

# FallbackToLogsOnError has the kubelet copy a failed container's log tail into Pod status, which
# cluster users can read; terminationMessagePath has it mount a file at that path. The API server
# defaults both to the values allowed here.
chute_shape_violation contains sprintf("container '%s' terminationMessagePolicy is '%s'", [container.name, policy]) if {
	some container in chutes_workload_all_containers
	policy := object.get(container, "terminationMessagePolicy", "File")
	policy != "File"
}

chute_shape_violation contains sprintf("container '%s' terminationMessagePath is '%s'", [container.name, path]) if {
	some container in chutes_workload_all_containers
	path := object.get(container, "terminationMessagePath", "/dev/termination-log")
	path != "/dev/termination-log"
}

# A probe's host has the kubelet connect from the node's network to that address, past
# NetworkPolicy, and the outcome reaches Events; httpHeaders shape the request. Without them a
# probe goes to the pod's own IP.
chute_probe_fields := [["httpGet", "host"], ["httpGet", "httpHeaders"], ["tcpSocket", "host"]]

chute_shape_violation contains sprintf("container '%s' %s sets %s.%s", [container.name, probe_name, action, field]) if {
	some container in chutes_workload_all_containers
	some probe_name in ["readinessProbe", "livenessProbe", "startupProbe"]
	some [action, field] in chute_probe_fields
	object.get(container, [probe_name, action, field], null) != null
}

# priorityClassName could let a chute preempt the guest's own pods; dnsConfig could point its name
# lookups at another resolver. nodeName stays allowed: the miner sets it, and the guest's cluster
# has one node, so another name only leaves the pod pending. An unset fsGroup is allowed: it does
# not apply to the hostPath cache mounts, and a set one must be chute_gid (above).
chute_shape_violation contains sprintf("pod spec sets %s", [field]) if {
	some field in ["hostUsers", "hostAliases", "priorityClassName", "dnsConfig"]
	object.get(chute_workload_spec, field, null) != null
}

# The API server defaults dnsPolicy to ClusterFirst before admission.
chute_shape_violation contains sprintf("dnsPolicy is '%s'", [policy]) if {
	policy := object.get(chute_workload_spec, "dnsPolicy", "ClusterFirst")
	policy != "ClusterFirst"
}

# Pod admission (DefaultTolerationSeconds) adds these two to every pod before this webhook runs;
# no other toleration is accepted.
chute_default_toleration(toleration) if {
	toleration.key in {"node.kubernetes.io/not-ready", "node.kubernetes.io/unreachable"}
	object.get(toleration, "operator", "Equal") == "Exists"
	toleration.effect == "NoExecute"
}

chute_shape_violation contains sprintf("toleration '%s' is set", [object.get(toleration, "key", "")]) if {
	some toleration in object.get(chute_workload_spec, "tolerations", [])
	not chute_default_toleration(toleration)
}

chute_shape_violation contains sprintf("runtimeClassName is '%s'", [runtime]) if {
	runtime := object.get(chute_workload_spec, "runtimeClassName", "nvidia")
	runtime != "nvidia"
}

chute_shape_violation contains sprintf("annotation '%s' is set", [key]) if {
	some key, _ in chute_workload_annotations
	startswith(key, "container.apparmor.security.beta.kubernetes.io/")
}

deny contains msg if {
	chutes_apply_pod_spec_rules
	chutes_is_chute_workload
	some violation in chute_shape_violation
	msg := sprintf("Chutes namespace: chute workload: %s", [violation])
}
