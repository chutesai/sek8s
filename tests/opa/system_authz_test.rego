# OPA tests: the OPA server answers queries and the health check, and nothing else.
# Run locally: make test-opa-policies
package system.authz

import future.keywords.if

test_allow_admission_query if {
	allow with input as {"method": "POST", "path": ["v1", "data", "kubernetes", "admission", "deny"]}
}

test_allow_health if {
	allow with input as {"method": "GET", "path": ["health"]}
}

test_deny_writing_a_policy if {
	not allow with input as {"method": "PUT", "path": ["v1", "policies", "chutes.rego"]}
}

test_deny_deleting_a_policy if {
	not allow with input as {"method": "DELETE", "path": ["v1", "policies", "chutes.rego"]}
}

test_deny_writing_data if {
	not allow with input as {"method": "PUT", "path": ["v1", "data", "kubernetes", "admission"]}
}

test_deny_patching_data if {
	not allow with input as {"method": "PATCH", "path": ["v1", "data"]}
}

test_deny_listing_policies if {
	not allow with input as {"method": "GET", "path": ["v1", "policies"]}
}

test_deny_reading_data_without_input if {
	not allow with input as {"method": "GET", "path": ["v1", "data", "kubernetes", "admission"]}
}

test_deny_other_endpoints if {
	not allow with input as {"method": "POST", "path": ["v1", "compile"]}
	not allow with input as {"method": "POST", "path": ["v0", "data"]}
	not allow with input as {"method": "GET", "path": ["metrics"]}
}
