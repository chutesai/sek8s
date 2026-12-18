# OPA tests for namespace.rego.
# Run: ./bin/opa test ansible/guest/roles/admission-controller/files/policies tests/opa -v
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

_namespace_request(operation, name, username, groups) := req if {
	req := {
		"operation": operation,
		"kind": {"group": "", "kind": "Namespace"},
		"name": name,
		"object": {"metadata": {"name": name}},
		"userInfo": {"username": username, "groups": groups},
	}
}

_admin := ["system:masters", "system:authenticated"]

test_allow_boot_admin_create_chart_namespaces if {
	every name in ["gpu-operator", "monitoring", "chutes-system", "chutes"] {
		req := _namespace_request("CREATE", name, "system:admin", _admin)
		count({m | deny[m]; contains(m, "Namespace")}) == 0 with input as {"request": req}
	}
}

test_deny_boot_admin_create_other_namespace if {
	req := _namespace_request("CREATE", "other", "system:admin", _admin)
	deny["Namespace CREATE operations are prohibited"] with input as {"request": req}
}

test_deny_boot_admin_update_chart_namespace if {
	req := _namespace_request("UPDATE", "chutes", "system:admin", _admin)
	deny["Namespace UPDATE operations are prohibited"] with input as {"request": req}
}

test_deny_boot_admin_delete_chart_namespace if {
	req := _namespace_request("DELETE", "chutes", "system:admin", _admin)
	deny["Namespace DELETE operations are prohibited"] with input as {"request": req}
}

test_deny_miner_create_chart_namespace if {
	req := _namespace_request("CREATE", "chutes", "miner", ["miner", "system:authenticated"])
	deny["Namespace CREATE operations are prohibited"] with input as {"request": req}
}
