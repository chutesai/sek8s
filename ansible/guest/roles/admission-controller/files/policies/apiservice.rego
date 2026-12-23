package kubernetes.admission

import future.keywords.contains
import future.keywords.if
import future.keywords.in

# Block API service manipulation
deny contains msg if {
    input.request.kind.kind == "APIService"
    input.request.kind.group == "apiregistration.k8s.io"
    not apiserver_local_apiservice
    msg := "Creation/modification of APIServices is prohibited"
}

# kube-apiserver registers a local APIService (no spec.service) for each group it serves itself,
# CRD groups included, and keeps retrying when refused. A local APIService is served by the
# apiserver itself; one with spec.service sends the group to a Service and stays blocked.
apiserver_local_apiservice if {
    input.request.userInfo.username == "system:apiserver"
    not input.request.object.spec.service
    not input.request.oldObject.spec.service
}
