#!/bin/bash
# /usr/local/bin/k3s-init-scripts/97-prune-sandbox-images.sh
# Removes sandbox (pause) images from the runtime's image store that are not the one this
# image configures. They are left behind when a new VM image ships a different sandbox image
# to a storage volume that already holds the previous one.
#
# The configured image is the digest reference on the `sandbox` line of the containerd config
# template. Nothing is removed unless that image is itself present in the store.
#
# Runs every boot (no run-once marker). Best-effort by design: this script MUST exit 0, since
# the post-start runner treats any non-zero exit as a failed boot. (Intentionally no `set -e`.)
#
# Args (optional): $1 = containerd config template

TMPL="${1:-/etc/chutes/containerd/config.toml.tmpl}"
LOG_FILE="${LOG_FILE:-/var/log/k3s-post-start.log}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

ctr_images() {
    k3s ctr -n k8s.io images "$@"
}

ref="$(sed -n 's/^[[:space:]]*sandbox[[:space:]]*=[[:space:]]*"\(.*\)"[[:space:]]*$/\1/p' "$TMPL" 2>/dev/null | head -n 1)"
case "$ref" in
    *@sha256:*) ;;
    *)
        log "No sandbox image digest reference in $TMPL — skipping sandbox image prune"
        exit 0
        ;;
esac
repo="${ref%@*}"
want="${ref#*@}"

# Columns: REF TYPE DIGEST SIZE PLATFORMS LABELS
if ! listing="$(ctr_images ls 2>/dev/null)"; then
    log "Image store not readable — skipping sandbox image prune"
    exit 0
fi

if ! awk -v d="$want" 'NR > 1 && $3 == d { found = 1 } END { exit !found }' <<< "$listing"; then
    log "Configured sandbox image $ref is not in the image store — skipping sandbox image prune"
    exit 0
fi

stale="$(awk -v r="$repo" -v d="$want" '
    NR > 1 && $3 != d && (index($1, r ":") == 1 || index($1, r "@") == 1) { print $3 }' <<< "$listing" | sort -u)"
if [ -z "$stale" ]; then
    log "No other sandbox images in the image store"
    exit 0
fi

while read -r digest; do
    [ -n "$digest" ] || continue
    # Every name for that image: its repository names and the runtime's image-ID names.
    awk -v r="$repo" -v d="$digest" '
        NR > 1 && $3 == d && (index($1, r ":") == 1 || index($1, r "@") == 1 || index($1, "sha256:") == 1) { print $1 }' <<< "$listing" |
        while read -r name; do
            log "Removing sandbox image $name ($digest)"
            ctr_images rm "$name" 2>&1 | tee -a "$LOG_FILE" || true
        done
done <<< "$stale"

log "Sandbox image prune complete"
exit 0
