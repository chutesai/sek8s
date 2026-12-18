#!/bin/bash
# setup-storage-bind-mounts.sh - Sync root filesystem data to storage volume and create bind mounts.
# Runs AFTER verify-storage.service, BEFORE k3s/containerd.
set -euo pipefail

LOG_TAG="setup-storage-bind-mounts"

log() {
    echo "$1"
    logger -t "$LOG_TAG" "$1" 2>/dev/null || true
}

STORAGE_BASE="/cache/storage"
MARKER_DIR="${STORAGE_BASE}/.sync-markers"

# Ensure storage volume is mounted
if ! mountpoint -q "$STORAGE_BASE"; then
    log "ERROR: $STORAGE_BASE is not mounted, cannot create bind mounts"
    exit 1
fi

# --- Helpers ---

# Exit unless every existing component of $STORAGE_BASE/<rel> is a real directory, not a link.
# Files on the volume are written at runtime (a hostPath pod mounts chutes-agent), and each
# step below would follow a link off it: mkdir -p, find -delete, rsync --delete, mount --bind,
# chown/chmod -R.
require_real_dirs() {
    local rel="$1" path="$STORAGE_BASE" part
    local IFS=/
    for part in $rel; do
        path="$path/$part"
        if [[ -L "$path" ]] || { [[ -e "$path" ]] && [[ ! -d "$path" ]]; }; then
            log "ERROR: $path is not a directory; refusing to use the storage volume"
            exit 1
        fi
    done
}

# One-time sync from root filesystem to storage, protected by a completion marker.
# If no marker exists the storage dir is wiped first to handle partially-interrupted syncs.
# Args: $1 = root fs path (source), $2 = storage path (destination), $3 = marker name
sync_once() {
    local root_path="$1"
    local storage_path="$2"
    local name="$3"
    local marker="${MARKER_DIR}/${name}.done"

    mkdir -p "$storage_path" "$root_path" "$MARKER_DIR"

    if [[ -f "$marker" ]]; then
        log "Sync marker exists for $name, skipping"
        return 0
    fi

    log "No sync marker for $name, cleaning and syncing from $root_path"
    find "$storage_path" -mindepth 1 ! -name "lost+found" -delete 2>/dev/null || true
    if rsync -a --exclude='lost+found' "$root_path/" "$storage_path/"; then
        touch "$marker"
        log "Synced $root_path -> $storage_path ($(du -sh "$storage_path" 2>/dev/null | cut -f1)), marker written"
    else
        log "ERROR: Failed to sync $root_path to $storage_path"
        exit 1
    fi
}

# Image directories refreshed into storage on every boot ("<root path> <storage subdir>").
# Each is RTMR3-measured from the root filesystem but read at runtime through a storage bind
# mount, so the storage copy must equal the current image's or rootfs-verify fails.
ALWAYS_SYNC_DIRS=(
    "/var/lib/rancher/k3s/server/manifests k3s/server/manifests"
    "/var/lib/kubelet/seccomp              kubelet/seccomp"
)

# Args: $1 = root fs path (source), $2 = storage subdir (destination)
always_sync_dir() {
    local src="$1"
    local dest="${STORAGE_BASE}/$2"
    if [[ -d "$src" ]]; then
        mkdir -p "$dest"
        # --checksum (-c) forces content-based comparison rather than mtime/size
        if rsync -ac --delete "$src/" "$dest/"; then
            log "Synced $src -> $dest"
        else
            log "ERROR: Failed to sync $src"
            exit 1
        fi
    fi
}

# Sync the admission-controller certs dir from root to storage. Post-fix this
# carries only the static openssl.cnf (server cert SANs) — the CA key/cert and
# server cert are ephemeral, generated at boot by generate-admission-cert. The
# --delete here clears any prior boot's ephemeral CA from storage so it is
# regenerated fresh, and is harmless because nothing in this dir is measured.
always_sync_admission_certs() {
    local src="/etc/admission-controller/certs"
    local dest="${STORAGE_BASE}/admission-controller-certs"
    if [[ -d "$src" ]]; then
        mkdir -p "$dest"
        # --checksum (-c): a same-size, same-mtime openssl.cnf with other content is replaced too.
        if rsync -ac --delete "$src/" "$dest/"; then
            log "Synced admission certs: $src -> $dest"
        else
            log "ERROR: Failed to sync admission certs"
            exit 1
        fi
    fi
}

always_sync_registries() {
    local src="/etc/rancher/k3s/registries.yaml"
    local dest="${STORAGE_BASE}/rancher-config/registries.yaml"
    if [[ -f "$src" ]]; then
        mkdir -p "${STORAGE_BASE}/rancher-config"
        if cp -a "$src" "$dest"; then
            log "Synced registries.yaml: $src -> $dest"
        else
            log "ERROR: Failed to sync registries.yaml"
            exit 1
        fi
    fi
}

# Create a bind mount from storage to target, skipping if already mounted correctly.
# Args: $1 = storage path (source), $2 = target mount path
create_bind_mount() {
    local source="$1"
    local target="$2"

    mkdir -p "$source"
    mkdir -p "$target"

    if mountpoint -q "$target"; then
        if [ "$(stat -c %d "$target")" = "$(stat -c %d "$source")" ]; then
            log "Bind mount already correct: $source -> $target"
        else
            log "ERROR: $target is mounted but not our bind mount (unexpected device). Cannot continue."
            exit 1
        fi
    else
        log "Creating bind mount: $source -> $target"
        if mount --bind "$source" "$target"; then
            log "Bind mount created: $source -> $target"
        else
            log "ERROR: Failed to create bind mount: $source -> $target"
            exit 1
        fi
    fi
}

# --- Storage volume layout ---
#
# SYNC_MOUNTS: one-time sync from root FS on first boot (marker-protected).
# MOUNT_ONLY:  no initial sync; content comes from always-sync helpers or runtime.
# Both get bind-mounted so all runtime writes go to storage.

SYNC_MOUNTS=(
    "k3s       /var/lib/rancher/k3s"
    "kubelet   /var/lib/kubelet"
)

MOUNT_ONLY=(
    "rancher-config             /etc/rancher/k3s"
    "admission-controller-certs /etc/admission-controller/certs"
    "chutes-agent               /var/lib/chutes/agent"
)

# Every storage path used below, checked before any of them is touched.
for entry in "${SYNC_MOUNTS[@]}" "${MOUNT_ONLY[@]}"; do
    read -r storage_subdir _ <<< "$entry"
    require_real_dirs "$storage_subdir"
done
for entry in "${ALWAYS_SYNC_DIRS[@]}"; do
    read -r _ storage_subdir <<< "$entry"
    require_real_dirs "$storage_subdir"
done
require_real_dirs ".sync-markers"
require_real_dirs "k3s/init-markers"
# A marker or registries.yaml that is anything but a regular file would be followed (a link),
# block the boot (a FIFO), or make every boot re-sync (a directory as a marker).
not_a_regular_file() {
    [[ -L "$1" ]] || { [[ -e "$1" ]] && [[ ! -f "$1" ]]; }
}
for entry in "${SYNC_MOUNTS[@]}"; do
    read -r storage_subdir _ <<< "$entry"
    if not_a_regular_file "${MARKER_DIR}/${storage_subdir}.done"; then
        log "ERROR: ${MARKER_DIR}/${storage_subdir}.done is a link or not a regular file; refusing to use the storage volume"
        exit 1
    fi
done
if not_a_regular_file "${STORAGE_BASE}/rancher-config/registries.yaml"; then
    log "ERROR: ${STORAGE_BASE}/rancher-config/registries.yaml is a link or not a regular file; refusing to use the storage volume"
    exit 1
fi

for entry in "${SYNC_MOUNTS[@]}"; do
    read -r storage_subdir root_path <<< "$entry"
    sync_once "$root_path" "${STORAGE_BASE}/${storage_subdir}" "$storage_subdir"
done

for entry in "${MOUNT_ONLY[@]}"; do
    read -r storage_subdir root_path <<< "$entry"
    mkdir -p "${STORAGE_BASE}/${storage_subdir}" "$root_path"
done

# Refresh static image files on every boot so new VM images update manifests, seccomp
# profiles, registries and certs without deleting the storage volume.
for entry in "${ALWAYS_SYNC_DIRS[@]}"; do
    read -r root_path storage_subdir <<< "$entry"
    always_sync_dir "$root_path" "$storage_subdir"
done
always_sync_registries
always_sync_admission_certs

for entry in "${SYNC_MOUNTS[@]}" "${MOUNT_ONLY[@]}"; do
    read -r storage_subdir root_path <<< "$entry"
    create_bind_mount "${STORAGE_BASE}/${storage_subdir}" "$root_path"
done

# --- Post-mount fixups for specific volumes ---

# k3s: ensure required subdirectories exist
mkdir -p "${STORAGE_BASE}/k3s/init-markers"
mkdir -p "$MARKER_DIR"

# chutes-agent: pod-friendly ownership (must match runAsUser/runAsGroup in pod spec). A hard link
# here can be another name for a file elsewhere on the volume (an image blob, a k3s manifest), which
# the chown would hand to the agent pod, so only directories and single-link regular files stay.
find "${STORAGE_BASE}/chutes-agent" -mindepth 1 \( \( -type f -links +1 \) -o \( ! -type f ! -type d \) \) \
    -print -delete | while IFS= read -r path; do
    log "Removed ${path}: not a directory or a single-link regular file"
done
chown -R 1000:1000 "${STORAGE_BASE}/chutes-agent"
chmod -R 755 "${STORAGE_BASE}/chutes-agent"

log "Bind mounts setup complete"
exit 0
