#!/bin/bash
# 03-k3s-validator-auth.sh: Create the validator-auth K8s Secret from this boot's per-VM
# ephemeral auth key.
#
# The cluster starts empty every boot, so the Secret never exists before this runs. The
# attestation proxy reads it through a required secretKeyRef, so its pod waits until the
# Secret exists and starts with this boot's value; no restart is needed.
#
# The per-VM ephemeral SS58 is written to /run/chutes/validator-ss58 (tmpfs) by the
# initramfs write-validator-auth script, which reads it from the boot attestation API
# response field vm_auth_ss58 in fetch_key_and_unlock (init-premount).
#
# Security model:
#   - The ephemeral SS58 rotates on every boot — no long-lived validator key in the VM.
#   - The delivery path (fetch_key_and_unlock) is measured into RTMR2 (initramfs).
#   - This script itself is measured into RTMR3 (via /usr/local/bin/k3s-init-scripts).
#   - The Secret is created at runtime and NOT in the measured manifest directory.
set -euo pipefail

LOG_FILE="/var/log/k3s-cluster-init.log"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [03-k3s-validator-auth] $1" | tee -a "$LOG_FILE"
}

# Retry a kubectl operation through a transient API blip. Even after wait_for_k3s gates on
# /openapi/v2, k3s can briefly refuse connections on :6443 while the apiserver listener settles
# after a `systemctl restart k3s`. Retry so a momentary blip does not fail the script — which,
# because this script is security-critical, would power the VM off. A GENUINELY unreachable API
# still exhausts the retries and exits non-zero, preserving that intended safe-failure behaviour.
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

# The Secret apply is a pipeline (client-side manifest gen | server-side apply); wrap it in a
# function so retry_kubectl can re-run the whole thing on a transient apply failure.
apply_validator_secret() {
    kubectl create secret generic validator-auth \
        --from-literal=allowed-validators="$VALIDATOR_SS58" \
        -n attestation-system \
        --dry-run=client -o yaml | kubectl apply -f -
}

# The k3s-post-start wrapper stages this file into $STAGED_DIR and runs this script under
# sek8s.k3s-init.03-k3s-validator-auth, which grants that directory. /run/chutes itself stays
# denied to this script (and to every other), so the fallback below only works unconfined.
VALIDATOR_SS58_FILE="${STAGED_DIR:-/run/chutes}/validator-ss58"

if [ ! -f "$VALIDATOR_SS58_FILE" ]; then
    log "ERROR: $VALIDATOR_SS58_FILE not found — initramfs write-validator-auth may have failed"
    exit 1
fi

VALIDATOR_SS58=$(cat "$VALIDATOR_SS58_FILE")

if [ -z "$VALIDATOR_SS58" ]; then
    log "ERROR: validator-ss58 is empty"
    exit 1
fi

log "Creating validator-auth Secret with ephemeral SS58 (${VALIDATOR_SS58:0:12}...)"

retry_kubectl apply_validator_secret

log "validator-auth Secret created"
