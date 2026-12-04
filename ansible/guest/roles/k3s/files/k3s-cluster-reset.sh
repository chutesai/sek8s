#!/bin/bash
# /usr/local/bin/k3s-cluster-reset.sh
# Starts a storage volume from an empty k3s cluster before k3s starts.
#
# Cluster setup is done at boot from this image: k3s creates its datastore, certificates and
# tokens, and the cluster-init scripts install the measured charts and write the miner
# credentials. A volume without the reset marker is brought to that starting point: any k3s
# datastore, certificates and keys, tokens and credential files, agent certificates and
# kubeconfigs, and cluster-init markers on it are removed. The image store, the containerd
# config and the preloaded image archives are kept.
#
# A new volume has none of this, so the same pass removes nothing and writes the marker. The
# marker is written only after every path is confirmed absent; any failure exits non-zero,
# which keeps k3s from starting.
#
# Args (all optional): $1 = k3s data dir, $2 = k3s config dir, $3 = marker file
set -euo pipefail

DATA_DIR="${1:-/var/lib/rancher/k3s}"
CONFIG_DIR="${2:-/etc/rancher/k3s}"
MARKER="${3:-/cache/storage/.sync-markers/cluster-reset.done}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [k3s-cluster-reset] $1"
}

if [[ -f "$MARKER" ]]; then
    log "Reset marker present, nothing to do"
    exit 0
fi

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

mkdir -p "$(dirname "$MARKER")"
date -u '+%Y-%m-%dT%H:%M:%SZ' > "$MARKER"
log "Removed $removed cluster state path(s) from $DATA_DIR; reset marker written"
