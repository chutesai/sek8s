# OPA tests for Service restrictions in chutes namespace.
# Chute services must be NodePort type with chutes/chute label.
# ExternalName services are blocked (traffic redirection attack).
# Run: ./bin/opa test ansible/guest/roles/admission-controller/files/policies tests/opa -v
package kubernetes.admission

import future.keywords.every
import future.keywords.if
import future.keywords.in

# =============================================================================
# Block ExternalName services in chutes namespace
# ExternalName services can redirect traffic to arbitrary internal services.
# =============================================================================

test_deny_externalname_service_in_chutes if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "Service"},
		"object": {
			"metadata": {
				"name": "redirect-to-internal",
				"labels": {"chutes/chute": "true"},
			},
			"spec": {
				"type": "ExternalName",
				"externalName": "attestation-service-internal.attestation-system.svc.cluster.local",
			},
		},
		"userInfo": {"username": "miner"},
	}
	count({m | deny[m]; contains(m, "ExternalName")}) > 0 with input as {"request": req}
}

# =============================================================================
# Block services without chutes/chute label in chutes namespace
# =============================================================================

test_deny_service_without_chute_label_in_chutes if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "Service"},
		"object": {
			"metadata": {
				"name": "rogue-service",
				"labels": {},
			},
			"spec": {
				"type": "NodePort",
				"ports": [{"port": 8000, "targetPort": 8000, "protocol": "TCP"}],
				"selector": {"app": "evil"},
			},
		},
		"userInfo": {"username": "miner"},
	}
	count({m | deny[m]; contains(m, "chutes/chute")}) > 0 with input as {"request": req}
}

test_deny_service_without_labels_in_chutes if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "Service"},
		"object": {
			"metadata": {
				"name": "rogue-service",
			},
			"spec": {
				"type": "NodePort",
				"ports": [{"port": 8000, "targetPort": 8000, "protocol": "TCP"}],
				"selector": {"app": "evil"},
			},
		},
		"userInfo": {"username": "miner"},
	}
	count({m | deny[m]; contains(m, "chutes/chute")}) > 0 with input as {"request": req}
}

# =============================================================================
# Allow legitimate chute services
# =============================================================================

test_allow_chute_nodeport_service if {
	req := {
		"operation": "CREATE",
		"namespace": "chutes",
		"kind": {"kind": "Service"},
		"object": {
			"metadata": {
				"name": "chute-svc-abc123",
				"labels": {
					"chutes/deployment-id": "abc123",
					"chutes/chute": "true",
					"chutes/chute-id": "test-chute",
					"chutes/version": "1.0",
				},
			},
			"spec": {
				"type": "NodePort",
				"externalTrafficPolicy": "Local",
				"selector": {"chutes/deployment-id": "abc123"},
				"ports": [
					{"port": 8000, "targetPort": 8000, "protocol": "TCP", "name": "chute-8000"},
					{"port": 8001, "targetPort": 8001, "protocol": "TCP", "name": "chute-8001"},
				],
			},
		},
		"userInfo": {"username": "miner"},
	}
	count({m | deny[m]; contains(m, "ExternalName")}) == 0 with input as {"request": req}
	count({m | deny[m]; contains(m, "chutes/chute")}) == 0 with input as {"request": req}
}

# =============================================================================
# System namespaces should not be affected
# =============================================================================

test_allow_service_in_system_namespace if {
	req := {
		"operation": "CREATE",
		"namespace": "attestation-system",
		"kind": {"kind": "Service"},
		"object": {
			"metadata": {
				"name": "attestation-service-internal",
				"labels": {"app": "attestation-service"},
			},
			"spec": {
				"type": "ClusterIP",
				"ports": [{"port": 8443, "targetPort": 8444, "protocol": "TCP"}],
			},
		},
		"userInfo": {"username": "system:serviceaccount:attestation-system:attestation-proxy"},
	}
	count({m | deny[m]; contains(m, "ExternalName")}) == 0 with input as {"request": req}
	count({m | deny[m]; contains(m, "chutes/chute")}) == 0 with input as {"request": req}
}

# =============================================================================
# Service fields: selector, type, external addresses
# =============================================================================

svc_spec := {
	"type": "NodePort",
	"externalTrafficPolicy": "Local",
	"selector": {"chutes/deployment-id": "abc123"},
	"ports": [{"port": 8000, "targetPort": 8000, "protocol": "TCP", "name": "chute-8000"}],
}

svc_req(spec, user, operation) := {
	"operation": operation,
	"namespace": "chutes",
	"kind": {"kind": "Service"},
	"object": {
		"metadata": {"name": "chute-svc-abc123", "labels": {"chutes/chute": "true"}},
		"spec": spec,
	},
	"userInfo": {"username": user},
}

svc_denies(req) := result if {
	result := {m | deny[m]; startswith(m, "Chutes namespace: Service ")} with input as {"request": req}
}

test_allow_the_chute_service_shape if {
	count(svc_denies(svc_req(svc_spec, "miner", "CREATE"))) == 0
	count(svc_denies(svc_req(object.union(svc_spec, {"type": "ClusterIP"}), "miner", "UPDATE"))) == 0
}

test_deny_service_field_departures if {
	cases := [
		{"spec": object.remove(svc_spec, ["selector"]), "msg": "Chutes namespace: Service spec.selector is empty"},
		{"spec": json.patch(svc_spec, [{"op": "replace", "path": "/selector", "value": {}}]), "msg": "Chutes namespace: Service spec.selector is empty"},
		{"spec": object.union(svc_spec, {"type": "LoadBalancer"}), "msg": "Chutes namespace: Service spec.type 'LoadBalancer' is not ClusterIP or NodePort"},
		{"spec": object.union(svc_spec, {"externalIPs": ["203.0.113.5"]}), "msg": "Chutes namespace: Service spec.externalIPs is set"},
		{"spec": object.union(svc_spec, {"loadBalancerIP": "203.0.113.5"}), "msg": "Chutes namespace: Service spec.loadBalancerIP is set"},
		{"spec": object.union(svc_spec, {"loadBalancerSourceRanges": ["0.0.0.0/0"]}), "msg": "Chutes namespace: Service spec.loadBalancerSourceRanges is set"},
	]
	every c in cases {
		svc_denies(svc_req(c.spec, "validator", "CREATE"))[c.msg]
		svc_denies(svc_req(c.spec, "miner", "UPDATE"))[c.msg]
	}
}

test_allow_service_fields_for_system_controllers if {
	spec := object.union(svc_spec, {"type": "LoadBalancer", "externalIPs": ["203.0.113.5"]})
	count(svc_denies(svc_req(spec, "system:serviceaccount:kube-system:endpoint-controller", "UPDATE"))) == 0
}

test_service_fields_apply_only_in_chutes if {
	req := object.union(svc_req(object.union(svc_spec, {"type": "LoadBalancer"}), "miner", "CREATE"), {"namespace": "monitoring"})
	count(svc_denies(req)) == 0
}
