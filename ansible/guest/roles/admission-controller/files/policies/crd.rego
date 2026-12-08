package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# Block CRD operations that could bypass controls (with K3s exemptions)
deny contains msg if {
    input.request.kind.kind == "CustomResourceDefinition"
    input.request.operation in ["CREATE", "UPDATE", "DELETE"]
    not helpers.is_bootstrap_operation
    not helpers.is_k3s_system_operation
    not k3s_crd_from_a_system_identity
    not helpers.is_gpu_operator_crd_operation
    not helpers.is_boot_admin_chart_crd_create
    
    msg := sprintf("CRD operation '%s' on '%s' is not allowed", [input.request.operation, input.request.name])
}

# k3s creates its *.cattle.io CRDs at every start, through its own system: identities. Cluster
# users (miner, validator) are not system: identities.
k3s_crd_from_a_system_identity if {
    helpers.is_k3s_system_crd
    startswith(input.request.userInfo.username, "system:")
}
