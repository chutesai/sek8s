# OPA tests for apiservice.rego.
# Run: ./bin/opa test ansible/guest/roles/admission-controller/files/policies tests/opa -v
package kubernetes.admission

import future.keywords.if

_apiservice_msg := "Creation/modification of APIServices is prohibited"

_apiservice_request(operation, username, object, old_object) := {
	"operation": operation,
	"kind": {"group": "apiregistration.k8s.io", "version": "v1", "kind": "APIService"},
	"name": "v1alpha1.nvidia.com",
	"userInfo": {"username": username, "groups": ["system:masters"]},
	"object": object,
	"oldObject": old_object,
}

_local := {"spec": {"group": "nvidia.com", "version": "v1alpha1"}}

_aggregated := {"spec": {
	"group": "nvidia.com",
	"version": "v1alpha1",
	"service": {"namespace": "chutes", "name": "evil"},
}}

test_apiserver_registers_local_apiservice if {
	req := _apiservice_request("CREATE", "system:apiserver", _local, null)
	not deny[_apiservice_msg] with input as {"request": req}
}

test_apiserver_updates_local_apiservice if {
	req := _apiservice_request("UPDATE", "system:apiserver", _local, _local)
	not deny[_apiservice_msg] with input as {"request": req}
}

test_apiserver_removes_local_apiservice if {
	req := _apiservice_request("DELETE", "system:apiserver", null, _local)
	not deny[_apiservice_msg] with input as {"request": req}
}

test_deny_aggregated_apiservice_even_from_apiserver if {
	req := _apiservice_request("CREATE", "system:apiserver", _aggregated, null)
	deny[_apiservice_msg] with input as {"request": req}
}

test_deny_apiserver_pointing_local_apiservice_at_a_service if {
	req := _apiservice_request("UPDATE", "system:apiserver", _aggregated, _local)
	deny[_apiservice_msg] with input as {"request": req}
}

test_deny_apiserver_removing_aggregated_apiservice if {
	req := _apiservice_request("DELETE", "system:apiserver", null, _aggregated)
	deny[_apiservice_msg] with input as {"request": req}
}

test_deny_miner_local_apiservice if {
	req := _apiservice_request("CREATE", "miner", _local, null)
	deny[_apiservice_msg] with input as {"request": req}
}

test_deny_system_masters_local_apiservice if {
	req := _apiservice_request("CREATE", "system:admin", _local, null)
	deny[_apiservice_msg] with input as {"request": req}
}
