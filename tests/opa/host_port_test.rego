# OPA tests: hostPort and hostIP are refused for users in every namespace.
# Run locally: make test-opa-policies
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

hp_container(port) := {"name": "app", "image": "parachutes/x:1", "ports": [port]}

hp_request(kind, namespace, user, spec) := req if {
	object := {
		"Pod": {"metadata": {}, "spec": spec},
		"Job": {"spec": {"template": {"spec": spec}}},
		"Deployment": {"spec": {"template": {"spec": spec}}},
		"DaemonSet": {"spec": {"template": {"spec": spec}}},
		"CronJob": {"spec": {"jobTemplate": {"spec": {"template": {"spec": spec}}}}},
	}[kind]
	req := {
		"operation": "CREATE",
		"namespace": namespace,
		"kind": {"kind": kind},
		"object": object,
		"userInfo": {"username": user},
	}
}

hp_denied(req, key) if {
	denied := {m | deny[m]} with input as {"request": req}
	some m in denied
	m == sprintf("Container 'app' sets %s, which is not allowed", [key])
}

test_deny_host_port_on_every_kind_and_namespace if {
	every kind in ["Pod", "Job", "Deployment", "DaemonSet", "CronJob"] {
		every namespace in ["chutes", "default", "monitoring"] {
			spec := {"containers": [hp_container({"containerPort": 8181, "hostPort": 8181})]}
			hp_denied(hp_request(kind, namespace, "miner", spec), "hostPort")
		}
	}
}

test_deny_host_ip if {
	spec := {"containers": [hp_container({"containerPort": 8443, "hostIP": "127.0.0.1"})]}
	hp_denied(hp_request("Pod", "chutes", "validator", spec), "hostIP")
}

test_deny_host_port_on_an_init_container if {
	spec := {"initContainers": [hp_container({"containerPort": 1, "hostPort": 1})], "containers": []}
	hp_denied(hp_request("Pod", "chutes", "miner", spec), "hostPort")
}

test_allow_container_port_without_host_port if {
	spec := {"containers": [hp_container({"containerPort": 8000, "protocol": "TCP"})]}
	not hp_denied(hp_request("Pod", "chutes", "miner", spec), "hostPort")
	not hp_denied(hp_request("Pod", "chutes", "miner", spec), "hostIP")
}

test_allow_host_port_for_a_system_controller if {
	spec := {"containers": [hp_container({"containerPort": 9100, "hostPort": 9100})]}
	not hp_denied(hp_request("DaemonSet", "monitoring", "system:serviceaccount:kube-system:daemon-set-controller", spec), "hostPort")
}
