package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# =============================================================================
# SERVICE RESTRICTIONS (chutes namespace)
# =============================================================================

deny contains msg if {
    input.request.kind.kind == "Service"
    input.request.namespace == "chutes"
    not helpers.is_system_or_controller_user
    input.request.object.spec.type == "ExternalName"
    msg := "ExternalName services are not allowed in chutes namespace (traffic redirection risk)"
}

deny contains msg if {
    input.request.kind.kind == "Service"
    input.request.namespace == "chutes"
    input.request.operation in ["CREATE", "UPDATE"]
    not helpers.is_system_or_controller_user
    not input.request.object.metadata.labels["chutes/chute"]
    msg := "Services in chutes namespace must have chutes/chute label"
}

# A chutes Service reaches chute pods through a NodePort or ClusterIP and its selector. Every pod
# in the namespace is a labelled chute workload, so any non-empty selector selects only chutes; a
# Service with no selector would route to endpoints set by hand. External IPs and load balancer
# fields would attach the Service to addresses outside the node.
chutes_service_violation contains "spec.selector is empty" if {
    count(object.get(input.request.object.spec, "selector", {})) == 0
}

chutes_service_violation contains sprintf("spec.type '%s' is not ClusterIP or NodePort", [t]) if {
    t := object.get(input.request.object.spec, "type", "ClusterIP")
    not t in {"ClusterIP", "NodePort"}
}

chutes_service_violation contains sprintf("spec.%s is set", [field]) if {
    some field in ["externalIPs", "loadBalancerIP", "loadBalancerSourceRanges"]
    value := object.get(input.request.object.spec, field, null)
    value != null
    value != []
    value != ""
}

deny contains msg if {
    input.request.kind.kind == "Service"
    input.request.namespace == "chutes"
    input.request.operation in ["CREATE", "UPDATE"]
    not helpers.is_system_or_controller_user
    some violation in chutes_service_violation
    msg := sprintf("Chutes namespace: Service %s", [violation])
}
