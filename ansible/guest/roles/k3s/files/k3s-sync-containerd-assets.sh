#!/bin/bash
# /usr/local/bin/k3s-sync-containerd-assets.sh
# Places this image's containerd config template and preloaded image archives into the k3s
# data directory before k3s starts. The data directory is on the storage volume, so a volume
# first used with another VM image holds that image's copies until this runs.
#
# Runs every boot and compares by checksum: files that already match are left alone, files
# that differ are replaced, and anything in the archive directory this image does not ship is
# removed, including k3s's import cache, so k3s imports this image's archives at start.
#
# Args (both optional): $1 = source dir, $2 = k3s agent dir
set -euo pipefail

SRC="${1:-/etc/chutes/containerd}"
DEST="${2:-/var/lib/rancher/k3s/agent}"
TMPL="config.toml.tmpl"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [k3s-sync-containerd-assets] $1"
}

if [[ ! -f "$SRC/$TMPL" || ! -d "$SRC/images" ]]; then
    log "ERROR: $SRC is missing $TMPL or images/"
    exit 1
fi

mkdir -p "$DEST/etc/containerd" "$DEST/images"
if changed="$(rsync -c --chmod=F0644 --out-format='%n' "$SRC/$TMPL" "$DEST/etc/containerd/$TMPL" &&
    rsync -rc --delete --chmod=F0644 --out-format='images/%n' "$SRC/images/" "$DEST/images/")"; then
    if [[ -n "$changed" ]]; then
        log "Updated in $DEST: $(echo "$changed" | tr '\n' ' ')"
    else
        log "$DEST already matches $SRC"
    fi
else
    log "ERROR: Failed to sync $SRC -> $DEST"
    exit 1
fi
