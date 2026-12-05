#!/bin/bash
# /usr/local/bin/k3s-cluster-reset.sh
# Starts every boot from an empty k3s cluster.
#
# The k3s data, config and kubelet directories are on the storage volume, which outlives the VM
# image. Before k3s starts, everything in them is removed except what this boot has already
# placed there or must keep:
#
#   k3s data dir   server/manifests/     the image's manifests (setup-storage-bind-mounts)
#                  agent/images/         preloaded image archives (k3s-sync-containerd-assets)
#                  agent/containerd/     the image store
#   k3s config dir registries.yaml       the image's registry config, merged by config-manager
#   kubelet dir    seccomp/              the image's seccomp profiles
#
# Everything else is rebuilt from this image at boot: k3s re-extracts its userspace bundle from
# the measured /usr/local/bin/k3s and creates its datastore, certificates and tokens,
# k3s-pre-start writes the k3s and kubelet config, k3s-sync-containerd-assets places the
# containerd config template, and the cluster-init scripts install the charts.
#
# A kept entry must not be a symbolic link and a kept directory must be a directory; otherwise
# this exits non-zero. Removal never follows a symbolic link or crosses into another filesystem.
# Any failure exits non-zero, which keeps k3s from starting.
#
# Args (all optional): $1 = k3s data dir, $2 = k3s config dir, $3 = kubelet dir
set -euo pipefail

DATA_DIR="${1:-/var/lib/rancher/k3s}"
CONFIG_DIR="${2:-/etc/rancher/k3s}"
KUBELET_DIR="${3:-/var/lib/kubelet}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [k3s-cluster-reset] $1"
}

fail() {
    log "ERROR: $1"
    exit 1
}

removed=0

# Remove every entry of $1 whose name is not in the remaining arguments. A name ending in "/"
# must be a directory, any other name a regular file. Kept entries are checked, not entered.
keep_only() {
    local dir="$1"
    shift
    local -A keep=()
    local name entry
    for name in "$@"; do
        keep["${name%/}"]="$name"
    done

    [[ -L "$dir" ]] && fail "$dir is a symbolic link"
    [[ -e "$dir" ]] || return 0
    [[ -d "$dir" ]] || fail "$dir is not a directory"

    shopt -s nullglob dotglob
    for entry in "$dir"/*; do
        name="${entry##*/}"
        if [[ -n "${keep[$name]+set}" ]]; then
            [[ -L "$entry" ]] && fail "$entry is a symbolic link"
            if [[ "${keep[$name]}" == */ ]]; then
                [[ -d "$entry" ]] || fail "$entry is not a directory"
            else
                [[ -f "$entry" ]] || fail "$entry is not a regular file"
            fi
            continue
        fi
        rm -rf --one-file-system -- "$entry"
        removed=$((removed + 1))
    done

    for entry in "$dir"/*; do
        name="${entry##*/}"
        [[ -n "${keep[$name]+set}" ]] || fail "$entry is still present"
    done
    shopt -u nullglob dotglob
}

keep_only "$DATA_DIR" server/ agent/
keep_only "$DATA_DIR/server" manifests/
keep_only "$DATA_DIR/agent" images/ containerd/
keep_only "$CONFIG_DIR" registries.yaml
keep_only "$KUBELET_DIR" seccomp/

log "Removed $removed path(s) from $DATA_DIR, $CONFIG_DIR and $KUBELET_DIR"
