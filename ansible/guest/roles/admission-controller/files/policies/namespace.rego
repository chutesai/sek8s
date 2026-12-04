package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

import data.helpers

# =============================================================================
# NAMESPACE OPERATIONS
# =============================================================================

# Block namespace operations, except the first-boot creation of the measured charts' namespaces
deny contains msg if {
    input.request.kind.kind == "Namespace"
    input.request.kind.group == ""  # Core API group
    input.request.operation in ["CREATE", "UPDATE", "DELETE"]
    not helpers.is_boot_admin_chart_namespace_create

    msg := sprintf("Namespace %s operations are prohibited", [input.request.operation])
}