#!/bin/bash
# 03-launch-token-writer.sh: Give the admission controller the one cluster right it needs.
#
# The mutating webhook exchanges a chute pod's launch token for one bound to this VM and hands it
# to the pod through a Secret in chutes, which miners cannot read. This creates the kube-system
# ServiceAccount it writes those Secrets as (allowed only to create Secrets in chutes) and mints a
# token for it into /run/admission-k8s (tmpfs, root:admission 0750), with the cluster CA.
#
# Runs every boot (NO .completed marker): the token lives on tmpfs and must be re-minted. Not in
# the controller's RuntimeDirectory, which systemd empties whenever the controller restarts.
set -euo pipefail

LOG_FILE="${LOG_FILE:-/var/log/k3s-cluster-init.log}"
CRED_DIR="/run/admission-k8s"
SERVICE_ACCOUNT="launch-token-writer"
TOKEN_DURATION="8760h"

# To stderr, so a retry's log line never ends up in a captured token.
log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [03-launch-token-writer] $1" | tee -a "$LOG_FILE" >&2
}

# Retry through a transient API blip while the apiserver listener settles (see
# 03-k3s-validator-auth.sh); a genuinely unreachable API still exhausts the retries.
retry_kubectl() {
    local attempts=10 delay=3 n=1
    until "$@"; do
        if [ "$n" -ge "$attempts" ]; then
            log "ERROR: kubectl failed after ${attempts} attempts: $*"
            return 1
        fi
        log "kubectl transient failure (attempt ${n}/${attempts}) — retrying in ${delay}s"
        sleep "$delay"
        n=$((n + 1))
    done
}

apply_rbac() {
    kubectl apply -f - <<EOF
apiVersion: v1
kind: ServiceAccount
metadata:
  name: ${SERVICE_ACCOUNT}
  namespace: kube-system
automountServiceAccountToken: false
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: ${SERVICE_ACCOUNT}
  namespace: chutes
rules:
  - apiGroups: [""]
    resources: ["secrets"]
    verbs: ["create"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: ${SERVICE_ACCOUNT}
  namespace: chutes
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: ${SERVICE_ACCOUNT}
subjects:
  - kind: ServiceAccount
    name: ${SERVICE_ACCOUNT}
    namespace: kube-system
EOF
}

# Write a credential file readable by the admission group only, replacing any earlier one whole.
write_credential() {
    local name="$1" content="$2"
    printf '%s' "$content" > "$CRED_DIR/$name.new"
    chown root:admission "$CRED_DIR/$name.new"
    chmod 0440 "$CRED_DIR/$name.new"
    mv -f "$CRED_DIR/$name.new" "$CRED_DIR/$name"
}

main() {
    log "Applying the ${SERVICE_ACCOUNT} ServiceAccount and its Role in chutes"
    retry_kubectl apply_rbac

    install -d -m 0750 -o root -g admission "$CRED_DIR"

    local token ca
    token=$(retry_kubectl kubectl create token "$SERVICE_ACCOUNT" -n kube-system \
        --duration="$TOKEN_DURATION")
    ca=$(kubectl config view --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' \
        | base64 -d)
    if [ -z "$token" ] || [ -z "$ca" ]; then
        log "ERROR: could not mint the ${SERVICE_ACCOUNT} token or read the cluster CA"
        exit 1
    fi

    write_credential token "$token"
    write_credential ca.crt "$ca"
    log "Wrote the ${SERVICE_ACCOUNT} token and cluster CA to ${CRED_DIR}"
}

main "$@"
