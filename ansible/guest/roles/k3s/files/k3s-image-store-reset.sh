#!/bin/bash
# /usr/local/bin/k3s-image-store-reset.sh
# Starts every boot with an image store that holds only verified content.
#
# The image store (agent/containerd) is on the storage volume, which outlives the VM image. Only its
# compressed content can be checked, since each blob is named by its sha256; nothing else in it
# (containerd's metadata database, unpacked layers, CRI and plugin state) is kept. Before k3s
# starts, without running containerd, this:
#   1. refuses an image store reached through a symlink;
#   2. removes every blob whose sha256 does not match its name, and anything in the blob directory
#      that is not a regular file with one link, named by 64 hex digits;
#   3. replaces the store with a new one holding only that blob directory.
# A pull then finds each layer already present and records it without downloading it (containerd's
# shared content policy): only the manifest is fetched, and the image is unpacked again. Blobs no
# image uses are removed at containerd's next content garbage collection.
# Runs after k3s-cluster-reset.sh, before k3s. Any failure exits non-zero, which keeps k3s from
# starting.
set -euo pipefail

ROOT=/var/lib/rancher/k3s/agent/containerd
CONTENT=io.containerd.content.v1.content/blobs
BLOBS="$ROOT/$CONTENT/sha256"
NEW="$ROOT.new"
OLD="$ROOT.old"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [k3s-image-store-reset] $1"
}

fail() {
    log "ERROR: $1"
    exit 1
}

# The store is on the storage volume: a symlink anywhere along its path or its blob directory would
# have the checks below run on other files than the ones k3s reads.
for path in "$ROOT" "$BLOBS"; do
    if [[ -e "$path" || -L "$path" ]] && [[ "$(realpath -e "$path" 2>/dev/null)" != "$path" ]]; then
        fail "$path is reached through a symlink"
    fi
done

# Left by a boot interrupted during the swap below; their content is dropped, never kept unchecked.
rm -rf --one-file-system -- "$NEW" "$OLD"
for path in "$NEW" "$OLD"; do
    [[ ! -e "$path" && ! -L "$path" ]] || fail "could not remove $path"
done

if [[ ! -e "$ROOT" ]]; then
    log "No image store yet; nothing to reset"
    exit 0
fi

# 1. Content: each blob is a regular file named by its sha256. Anything else there (a symlink, a
# directory, another name, or a file with another name elsewhere on the volume, which could be
# changed through that name after its check) is never hashed, so it is removed unchecked. The
# hashes are then read whole: one line per blob, each "<64 hex>  <64 hex>".
bad=0
kept=0
if [[ -d "$BLOBS" ]]; then
    find_other() {
        find "$BLOBS" -mindepth 1 -maxdepth 1 -regextype posix-extended \
            \( ! -type f -o -links +1 -o ! -regex '.*/[0-9a-f]{64}' \) -print0
    }
    while IFS= read -r -d '' path; do
        log "content entry ${path##*/} is not a single-link regular file named by its digest; removing it"
        rm -rf --one-file-system -- "$path"
        bad=$((bad + 1))
    done < <(find_other)
    remaining="$(find_other | tr '\0' '\n')" || fail "could not list the blob directory"
    [[ -z "$remaining" ]] || fail "could not remove content entries: $remaining"

    blobs="$(find "$BLOBS" -mindepth 1 -maxdepth 1 -printf '%f\n')" || fail "could not list blobs"
    hashes="$(cd "$BLOBS" && printf '%s' "$blobs" | xargs -r -P "$(nproc)" -n 16 sha256sum --)" ||
        fail "could not hash the blobs"
    [[ "$(grep -c . <<<"$blobs")" == "$(grep -c . <<<"$hashes")" ]] ||
        fail "the hashes do not cover every blob"
    declare -A hashed=()
    while read -r line; do
        [[ -n "$line" ]] || continue
        [[ "$line" =~ ^([0-9a-f]{64})\ \ ([0-9a-f]{64})$ ]] || fail "unexpected hash line: $line"
        actual="${BASH_REMATCH[1]}" name="${BASH_REMATCH[2]}"
        [[ -z "${hashed[$name]:-}" ]] || fail "blob $name hashed twice"
        hashed[$name]=1
        if [[ "$actual" == "$name" ]]; then
            kept=$((kept + 1))
            continue
        fi
        log "content sha256:$name does not match its name; removing it"
        rm -f -- "$BLOBS/$name"
        [[ ! -e "$BLOBS/$name" ]] || fail "could not remove content sha256:$name"
        bad=$((bad + 1))
    done <<<"$hashes"
fi

# 2. A new store holding only the checked blob directory replaces the old one, which is then removed
# whole.
mkdir -m 0700 "$NEW"
mkdir -p "$NEW/$CONTENT"
if [[ -d "$BLOBS" ]]; then
    mv -T -- "$BLOBS" "$NEW/$CONTENT/sha256"
fi
mv -T -- "$ROOT" "$OLD"
mv -T -- "$NEW" "$ROOT"
rm -rf --one-file-system -- "$OLD"
[[ ! -e "$OLD" ]] || fail "could not remove $OLD"

log "Kept $kept verified blob(s); removed $bad other content entries and the rest of the store"
