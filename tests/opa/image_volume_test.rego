# Image volumes are refused for every pod-bearing kind, user and namespace.
# Run: make test-opa-policies
package kubernetes.admission

import future.keywords.if
import future.keywords.in

imgvol_msg := "Image volume 'layer' is not allowed."

imgvol_spec(volumes) := {
	"containers": [{"name": "c", "image": "registry.chutes.ai/org/app@sha256:abc"}],
	"volumes": volumes,
}

imgvol_volume := {"name": "layer", "image": {"reference": "registry.chutes.ai/org/data:latest"}}

imgvol_request(kind, operation, namespace, username, object) := {"request": {
	"operation": operation,
	"namespace": namespace,
	"kind": {"kind": kind},
	"userInfo": {"username": username, "groups": []},
	"object": object,
}}

test_deny_pod_with_image_volume if {
	req := imgvol_request("Pod", "CREATE", "default", "miner", {"spec": imgvol_spec([imgvol_volume])})
	deny[imgvol_msg] with input as req
}

test_deny_pod_update_with_image_volume if {
	req := imgvol_request("Pod", "UPDATE", "default", "miner", {"spec": imgvol_spec([imgvol_volume])})
	deny[imgvol_msg] with input as req
}

test_deny_image_volume_by_digest if {
	volume := {"name": "layer", "image": {"reference": "registry.chutes.ai/org/data@sha256:abc"}}
	req := imgvol_request("Pod", "CREATE", "default", "miner", {"spec": imgvol_spec([volume])})
	deny[imgvol_msg] with input as req
}

test_deny_image_volume_from_system_user if {
	req := imgvol_request(
		"Pod", "CREATE", "kube-system", "system:serviceaccount:kube-system:job-controller",
		{"spec": imgvol_spec([imgvol_volume])},
	)
	deny[imgvol_msg] with input as req
}

test_deny_workload_templates_with_image_volume if {
	every kind in ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"] {
		req := imgvol_request(kind, "CREATE", "default", "miner", {"spec": {"template": {"spec": imgvol_spec([imgvol_volume])}}})
		deny[imgvol_msg] with input as req
	}
}

test_deny_cronjob_with_image_volume if {
	object := {"spec": {"jobTemplate": {"spec": {"template": {"spec": imgvol_spec([imgvol_volume])}}}}}
	req := imgvol_request("CronJob", "CREATE", "default", "miner", object)
	deny[imgvol_msg] with input as req
}

test_other_volume_types_do_not_match if {
	volumes := [{"name": "layer", "emptyDir": {}}, {"name": "cfg", "configMap": {"name": "x"}}]
	req := imgvol_request("Pod", "CREATE", "default", "miner", {"spec": imgvol_spec(volumes)})
	not deny[imgvol_msg] with input as req
}

test_delete_does_not_match if {
	req := imgvol_request("Pod", "DELETE", "default", "miner", {"spec": imgvol_spec([imgvol_volume])})
	not deny[imgvol_msg] with input as req
}
