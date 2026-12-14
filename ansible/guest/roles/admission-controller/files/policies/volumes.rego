package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# =============================================================================
# VOLUME MOUNT RESTRICTIONS
# =============================================================================

deny contains msg if {
	input.request.operation == "CREATE"
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user

	# Check Pod directly
	input.request.kind.kind == "Pod"
	volume := input.request.object.spec.volumes[_]
	volume.hostPath
	not is_allowed_hostpath(volume.hostPath.path, input.request.object)
	msg := sprintf("hostPath volume '%s' not allowed.", [volume.hostPath.path])
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	# Check Deployment/StatefulSet/DaemonSet templates
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"]
	volume := input.request.object.spec.template.spec.volumes[_]
	volume.hostPath
	not is_allowed_hostpath(volume.hostPath.path, input.request.object)
	msg := sprintf("hostPath volume '%s' not allowed.", [volume.hostPath.path])
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	# Check Job templates
	input.request.kind.kind == "Job"
	volume := input.request.object.spec.template.spec.volumes[_]
	volume.hostPath
	not is_allowed_hostpath(volume.hostPath.path, input.request.object)
	msg := sprintf("Job hostPath volume '%s' not allowed. Use emptyDir for temporary storage.", [volume.hostPath.path])
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	# Check CronJob templates
	input.request.kind.kind == "CronJob"
	volume := input.request.object.spec.jobTemplate.spec.template.spec.volumes[_]
	volume.hostPath
	not is_allowed_hostpath(volume.hostPath.path, input.request.object)
	msg := sprintf("CronJob hostPath volume '%s' not allowed.", [volume.hostPath.path])
}

# =============================================================================
# HOSTPATH ALLOWLIST HELPERS
# =============================================================================

# Reject any path containing traversal sequences. Kubelet normalizes paths
# before the admission request reaches OPA, so this should never fire in
# practice — it's defense-in-depth against hypothetical bypass.
is_path_traversal(path) if contains(path, "..")

# Cache path: /var/snap/cache exactly, or one directory directly below it (a chute's own cache
# directory). Nothing deeper: a chute writes inside its directory, so every path component
# below that level is content the chute controls, and a host path is resolved on the host
# before it is mounted. The cache root itself is mounted only by cache-init (see below).
is_cache_hostpath(path) if {
	not is_path_traversal(path)
	path == "/var/snap/cache"
}

is_cache_hostpath(path) if {
	not is_path_traversal(path)
	regex.match(`^/var/snap/cache/[A-Za-z0-9][A-Za-z0-9._-]*$`, path)
}

# Image from the validator registry (cosign-verified chute images).
# data.config.validator_registry is set at deploy time via config.json
# (e.g. "myvalidator.localregistry.chutes.ai:30500").
# lower() is required because k8s/containerd normalise registry hostnames
# to lowercase while the Ansible config may carry a mixed-case SS58 address.
# Require a "/" delimiter after the registry to prevent prefix collisions
# (e.g. "evil.localregistry.chutes.ai.evil.com/...").
has_validator_registry_image(pod_spec) if {
	container := pod_spec.containers[_]
	startswith(lower(container.image), concat("", [lower(data.config.validator_registry), "/"]))
}

# Image from parachutes/chutes-agent (cosign-verified via parachutes org key).
# Require [:@] delimiter after the image name to prevent prefix collisions
# (e.g. "parachutes/chutes-agent-evil" must not match).
has_agent_image(pod_spec) if {
	container := pod_spec.containers[_]
	regex.match("^parachutes/chutes-agent[:@]", lower(container.image))
}

# =============================================================================
# CACHE HOSTPATH: chute label + validator registry image + chutes namespace
# =============================================================================

# Pod: chute label + validator registry image
is_allowed_hostpath(path, obj) if {
	is_cache_hostpath(path)
	input.request.namespace == "chutes"
	obj.metadata.labels["chutes/chute"] == "true"
	has_validator_registry_image(obj.spec)
}

# Job/Deployment/etc: chute label on template + validator registry image
is_allowed_hostpath(path, obj) if {
	is_cache_hostpath(path)
	input.request.namespace == "chutes"
	obj.spec.template.metadata.labels["chutes/chute"] == "true"
	has_validator_registry_image(obj.spec.template.spec)
}

# =============================================================================
# AGENT HOSTPATH: agent label + parachutes/chutes-agent image + chutes-system namespace
# =============================================================================

# Pod
is_allowed_hostpath(path, obj) if {
	path == "/var/lib/chutes/agent"
	input.request.namespace == "chutes-system"
	obj.metadata.labels["app.kubernetes.io/name"] == "agent"
	has_agent_image(obj.spec)
}

# Deployment/etc: agent label on template
is_allowed_hostpath(path, obj) if {
	path == "/var/lib/chutes/agent"
	input.request.namespace == "chutes-system"
	obj.spec.template.metadata.labels["app.kubernetes.io/name"] == "agent"
	has_agent_image(obj.spec.template.spec)
}

# =============================================================================
# FULL CACHE MOUNT: only the cache-cleaner init container may mount the tree root
# =============================================================================
# /var/snap/cache is a pod-level volume so cache-init can scan the tree for eviction. Volumes are
# pod-scoped, so without this any other container in the pod could mount it too — the tree is 2775
# owned 1000:1000 and chute containers run as 1000, i.e. every chute's weights. Anchored on
# chutes_is_cache_cleaner_init (name + signed image), which the miner cannot forge.

is_full_cache_volume(volume) if {
	volume.hostPath.path == "/var/snap/cache"
}

full_cache_volume_names(spec) := {volume.name |
	some volume in object.get(spec, "volumes", [])
	is_full_cache_volume(volume)
}

mounts_full_cache(container, spec) if {
	some mount in object.get(container, "volumeMounts", [])
	mount.name in full_cache_volume_names(spec)
}

# Every container that must NOT reach the whole cache tree: all main and ephemeral containers,
# plus any init container that is not the cache cleaner.
cache_restricted_containers(spec) := array.concat(
	array.concat(
		object.get(spec, "containers", []),
		object.get(spec, "ephemeralContainers", []),
	),
	[container |
		some container in object.get(spec, "initContainers", [])
		not chutes_is_cache_cleaner_init(container)
	],
)

full_cache_mount_msg(container) := sprintf(
	"Container '%s' may not mount the shared cache root '/var/snap/cache'; only the cache-cleaner init container may. Use the per-chute cache volume.",
	[container.name],
)

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	input.request.kind.kind == "Pod"
	spec := input.request.object.spec
	some container in cache_restricted_containers(spec)
	mounts_full_cache(container, spec)
	msg := full_cache_mount_msg(container)
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"]
	spec := input.request.object.spec.template.spec
	some container in cache_restricted_containers(spec)
	mounts_full_cache(container, spec)
	msg := full_cache_mount_msg(container)
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart

	input.request.kind.kind == "CronJob"
	spec := input.request.object.spec.jobTemplate.spec.template.spec
	some container in cache_restricted_containers(spec)
	mounts_full_cache(container, spec)
	msg := full_cache_mount_msg(container)
}

# =============================================================================
# PER-CHUTE CACHE MOUNT MUST MATCH A VERIFIED LAUNCH TOKEN
# =============================================================================
# The per-chute path must be /var/snap/cache/<chute_id> for the chute_id of the pod's launch token
# (CHUTES_LAUNCH_JWT in the container named "chute", so a second token elsewhere cannot be selected
# instead). The token's claims are read only once it verifies: ES256 under the launch-token public
# key the admission controller passes as input.launch_token_public_key (from the signing-key bundle
# the initramfs verifies at boot), issuer "chutes". Without the key nothing verifies (fail closed).
#
# On a new chute Pod the mutating webhook exchanges that token for one bound to this VM, stores it
# in a Secret the pod reads through valueFrom.secretKeyRef, and records the original in the Pod's
# chutes.ai/launch-token annotation; the original is what these rules check. Only that webhook
# writes a secretKeyRef here (cluster users may not, see chutes.rego), so the annotation is read
# only for a Pod whose token env is one.
#
# Images are pinned to a digest only when a Pod is created, so the check is in two parts:
# - workloads created or updated by a cluster user: the token has not expired;
# - every Pod created, including by a controller from a template, with or without a cache mount:
#   the token's image_oci_digest is the digest the chute container is pinned to, so the pod the
#   exchanged token reaches runs the chute's own image. Expiry is not checked there, so a controller
#   re-creating a pod from an unchanged template is not refused.

chutes_launch_tokens(spec) := {token |
	some container in object.get(spec, "containers", [])
	container.name == "chute"
	some env_var in object.get(container, "env", [])
	env_var.name == "CHUTES_LAUNCH_JWT"
	token := chutes_launch_token(env_var)
}

chutes_launch_token(env_var) := object.get(env_var, "value", "") if {
	not chutes_launch_token_exchanged(env_var)
}

chutes_launch_token(env_var) := annotations["chutes.ai/launch-token"] if {
	chutes_launch_token_exchanged(env_var)
	input.request.kind.kind == "Pod"
	annotations := object.get(input.request.object.metadata, "annotations", {})
}

chutes_launch_token_exchanged(env_var) if {
	object.get(object.get(env_var, "valueFrom", {}), "secretKeyRef", null) != null
}

chutes_launch_claims(spec) := payload if {
	some token in chutes_launch_tokens(spec)
	key := object.get(input, "launch_token_public_key", "")
	key != ""
	io.jwt.verify_es256(token, key)
	[header, payload, _] := io.jwt.decode(token)
	header.alg == "ES256"
	payload.iss == "chutes"
	is_string(payload.chute_id)
	payload.chute_id != ""
}

# Cache-tree mounts, excluding the root itself (covered above).
chutes_per_chute_cache_paths(spec) := {path |
	some volume in object.get(spec, "volumes", [])
	path := object.get(object.get(volume, "hostPath", {}), "path", "")
	startswith(path, "/var/snap/cache/")
}

# Either a different chute, or no token that verifies.
chutes_cache_path_unverified(spec) := path if {
	some path in chutes_per_chute_cache_paths(spec)
	path != sprintf("/var/snap/cache/%s", [chutes_launch_claims(spec).chute_id])
}

chutes_cache_path_unverified(spec) := path if {
	some path in chutes_per_chute_cache_paths(spec)
	not chutes_launch_claims(spec)
}

# A verified token whose exp is absent or past.
chutes_launch_token_expired(spec) if {
	count(chutes_per_chute_cache_paths(spec)) > 0
	not is_number(chutes_launch_claims(spec).exp)
}

chutes_launch_token_expired(spec) if {
	count(chutes_per_chute_cache_paths(spec)) > 0
	chutes_launch_claims(spec).exp * 1000000000 <= time.now_ns()
}

# The digest after "@" in the chute container's image; "" for a tag-only reference.
chutes_chute_image_digest(spec) := digest if {
	some container in object.get(spec, "containers", [])
	container.name == "chute"
	parts := split(object.get(container, "image", ""), "@")
	count(parts) == 2
	digest := parts[1]
} else := ""

# A verified token, and a chute container not pinned to a digest or pinned to another image than
# the token's image_oci_digest (absent counts as another).
chutes_launch_image_unbound(spec) if {
	chutes_launch_claims(spec)
	chutes_chute_image_digest(spec) == ""
}

chutes_launch_image_unbound(spec) if {
	claims := chutes_launch_claims(spec)
	object.get(claims, "image_oci_digest", "") != chutes_chute_image_digest(spec)
}

chutes_cache_binding_msg(path) := sprintf(
	"Chutes namespace: cache hostPath '%s' does not match the chute_id in this pod's launch token",
	[path],
)

chutes_launch_expired_msg := "Chutes namespace: the launch token has expired"

chutes_launch_image_msg := "Chutes namespace: the launch token's image_oci_digest is not the chute container's pinned image"

chutes_cluster_user_workload_spec := input.request.object.spec if {
	input.request.kind.kind == "Pod"
}

chutes_cluster_user_workload_spec := input.request.object.spec.template.spec if {
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"]
}

# Workloads from cluster users: path and expiry.
deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart
	input.request.namespace == "chutes"
	msg := chutes_cache_binding_msg(chutes_cache_path_unverified(chutes_cluster_user_workload_spec))
}

deny contains chutes_launch_expired_msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	helpers.is_pod_resource
	not helpers.is_system_or_controller_user
	not helpers.is_rollout_restart
	input.request.namespace == "chutes"
	chutes_launch_token_expired(chutes_cluster_user_workload_spec)
}

# Every Pod created, whoever creates it: path and pinned image.
deny contains msg if {
	input.request.operation == "CREATE"
	input.request.kind.kind == "Pod"
	input.request.namespace == "chutes"
	msg := chutes_cache_binding_msg(chutes_cache_path_unverified(input.request.object.spec))
}

deny contains chutes_launch_image_msg if {
	input.request.operation == "CREATE"
	input.request.kind.kind == "Pod"
	input.request.namespace == "chutes"
	chutes_launch_image_unbound(input.request.object.spec)
}

# The mutating webhook moves every chute Pod's token into a Secret or denies the Pod; one created
# with the token still in plain skipped the exchange.
chutes_launch_plain_msg := "Chutes namespace: the chute container's launch token was not exchanged"

deny contains chutes_launch_plain_msg if {
	input.request.operation == "CREATE"
	input.request.kind.kind == "Pod"
	input.request.namespace == "chutes"
	some container in object.get(input.request.object.spec, "containers", [])
	container.name == "chute"
	some env_var in object.get(container, "env", [])
	env_var.name == "CHUTES_LAUNCH_JWT"
	object.get(env_var, "value", "") != ""
}

# The log shipper and the API know a pod's launch by its chutes/config-id label (required by
# chutes.rego), and the attestation service binds it into the pod's quote, so it must be the
# config of the pod's verified launch token.
chutes_launch_config_label_msg := "Chutes namespace: the pod's config-id label is not the config of its launch token"

chutes_launch_config_labelled(pod) if {
	chutes_launch_claims(pod.spec).sub == object.get(pod.metadata, ["labels", "chutes/config-id"], "")
}

deny contains chutes_launch_config_label_msg if {
	input.request.operation == "CREATE"
	input.request.kind.kind == "Pod"
	input.request.namespace == "chutes"
	not chutes_launch_config_labelled(input.request.object)
}

# The attestation service binds a chute pod's chutes/chute-id label into its quote, so it must be
# the chute of the pod's verified launch token.
chutes_launch_chute_label_msg := "Chutes namespace: the pod's chute-id label is not the chute of its launch token"

chutes_launch_chute_labelled(pod) if {
	chutes_launch_claims(pod.spec).chute_id == object.get(pod.metadata, ["labels", "chutes/chute-id"], "")
}

deny contains chutes_launch_chute_label_msg if {
	input.request.operation == "CREATE"
	input.request.kind.kind == "Pod"
	input.request.namespace == "chutes"
	not chutes_launch_chute_labelled(input.request.object)
}

# =============================================================================
# IMAGE VOLUMES
# =============================================================================
# An image volume names an OCI reference outside the container lists, so it is
# neither signature-checked nor pinned to a digest. No workload here uses one;
# refused for every user and namespace.

image_volume_pod_spec := input.request.object.spec if {
	input.request.kind.kind == "Pod"
}

image_volume_pod_spec := input.request.object.spec.template.spec if {
	input.request.kind.kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"]
}

image_volume_pod_spec := input.request.object.spec.jobTemplate.spec.template.spec if {
	input.request.kind.kind == "CronJob"
}

deny contains msg if {
	input.request.operation in ["CREATE", "UPDATE"]
	volume := image_volume_pod_spec.volumes[_]
	object.get(volume, "image", null) != null
	msg := sprintf("Image volume '%s' is not allowed.", [volume.name])
}
