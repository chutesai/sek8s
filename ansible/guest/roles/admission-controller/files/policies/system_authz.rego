package system.authz

import future.keywords.if

# OPA runs with --authorization=basic and asks this rule about every API request. Only queries
# (POST with input under /v1/data) and the health check are answered: no policy or data can be
# written, listed or deleted through the API.

default allow := false

allow if {
	input.method == "POST"
	input.path[0] == "v1"
	input.path[1] == "data"
}

allow if {
	input.method == "GET"
	input.path == ["health"]
}
