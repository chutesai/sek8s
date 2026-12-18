#!/bin/bash
# /usr/local/bin/k3s-init-scripts/03-k3s-validator-kubeconfig.sh
# Mints the validator user's kubeconfig (k3s-user-kubeconfig.sh).
#
# It is stored as attestation-system/validator-kubeconfig: the attestation proxy mounts it and
# serves it on its external port to the validator key set by 03-k3s-validator-auth.sh. The miner
# user holds no access to that Secret.
set -euo pipefail

export CERT_NAME="validator"
export STORE_NAMESPACE="attestation-system"

exec bash "${USER_KUBECONFIG_SCRIPT:-/usr/local/bin/k3s-user-kubeconfig.sh}"
