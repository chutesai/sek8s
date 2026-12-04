#!/bin/bash
# /usr/local/bin/k3s-cluster-reset.sh
# Starts every boot from an empty k3s cluster.
#
# Cluster setup is done at boot from this image: k3s creates its datastore, certificates and
# tokens, and the cluster-init scripts install the measured charts and write the miner
# credentials. Before k3s starts, anything of that kind left on the storage volume is removed:
# the k3s datastore, certificates and keys, tokens and credential files, agent certificates and
# kubeconfigs, and cluster-init markers. The image store, the containerd config and the
# preloaded image archives are kept.
#
# A new volume has none of this, so the same pass removes nothing. Every path is confirmed
# absent afterwards; any failure exits non-zero, which keeps k3s from starting.
#
# Args (both optional): $1 = k3s data dir, $2 = k3s config dir
set -euo pipefail

DATA_DIR="${1:-/var/lib/rancher/k3s}"
CONFIG_DIR="${2:-/etc/rancher/k3s}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [k3s-cluster-reset] $1"
}

paths=(
    "$DATA_DIR/server/db"
    "$DATA_DIR/server/tls"
    "$DATA_DIR/server/cred"
    "$DATA_DIR/server/token"
    "$DATA_DIR/server/agent-token"
    "$DATA_DIR/server/node-token"
    "$DATA_DIR/init-markers"
    "$CONFIG_DIR/k3s.yaml"
)
shopt -s nullglob
paths+=("$DATA_DIR"/agent/*.crt "$DATA_DIR"/agent/*.key "$DATA_DIR"/agent/*.kubeconfig)
shopt -u nullglob

removed=0
for path in "${paths[@]}"; do
    if [[ -e "$path" || -L "$path" ]]; then
        rm -rf -- "$path"
        removed=$((removed + 1))
    fi
done

for path in "${paths[@]}"; do
    if [[ -e "$path" || -L "$path" ]]; then
        log "ERROR: $path is still present"
        exit 1
    fi
done

log "Removed $removed cluster state path(s) from $DATA_DIR"
