#!/bin/bash
# /usr/local/bin/k3s-init-scripts/03-k3s-miner-kubeconfig.sh
# Mints the miner user's kubeconfig (k3s-user-kubeconfig.sh).
#
# It is stored as default/miner-kubeconfig, where the agent reads it and serves it to the miner
# key.
set -euo pipefail

export CERT_NAME="miner"

exec bash "${USER_KUBECONFIG_SCRIPT:-/usr/local/bin/k3s-user-kubeconfig.sh}"
