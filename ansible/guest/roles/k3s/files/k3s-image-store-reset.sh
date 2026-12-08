#!/bin/bash
# /usr/local/bin/k3s-image-store-reset.sh
# Starts every boot with a verified image store and no unpacked layers.
#
# The image store (agent/containerd) is on the storage volume, which outlives the VM image. Its
# compressed content is addressed by digest and can be checked; the unpacked layers (snapshots)
# cannot. So before k3s starts, this:
#   1. refuses an image store reached through a symlink, and runs k3s's own containerd,
#      standalone, on it with a private socket;
#   2. removes every content blob whose sha256 does not match its name, and anything in the blob
#      directory that is not a regular file;
#   3. removes every image record named for a digest (repo@sha256:X) that points elsewhere;
#   4. removes every container record (all stale after k3s-cluster-reset.sh) and every snapshot;
#   5. stops it, and removes the overlayfs snapshotter's directory, which nothing refers to now.
# Runs after k3s-cluster-reset.sh, before k3s. containerd's CRI unpacks each image again from its
# verified content the first time a container uses it; nothing is downloaded again.
#
# Removal goes through containerd so its metadata database (meta.db) and the snapshot directories
# stay consistent. Any failure exits non-zero, which keeps k3s from starting.
set -euo pipefail

K3S=/usr/local/bin/k3s
DATA_DIR=/var/lib/rancher/k3s/data
ROOT=/var/lib/rancher/k3s/agent/containerd
RUN=/run/k3s-image-store-reset
SOCK="$RUN/containerd.sock"
BLOBS="$ROOT/io.containerd.content.v1.content/blobs/sha256"
SNAPSHOTTER="$ROOT/io.containerd.snapshotter.v1.overlayfs"
NAMESPACE=k8s.io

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

if [[ ! -f "$ROOT/io.containerd.metadata.v1.bolt/meta.db" ]]; then
    log "No image store yet; nothing to reset"
    exit 0
fi

# k3s-cluster-reset.sh removed the extracted userspace bundle; running any bundled tool through
# the measured k3s binary extracts it again.
"$K3S" ctr --version >/dev/null || fail "could not extract the k3s userspace bundle"
BIN="$(readlink -f "$DATA_DIR/current")/bin"
[[ -x "$BIN/containerd" && -x "$BIN/ctr" ]] || fail "containerd not found in $BIN"

rm -rf "$RUN"
mkdir -p -m 0700 "$RUN"
cat >"$RUN/config.toml" <<EOF
version = 3
root = "$ROOT"
state = "$RUN/state"
disabled_plugins = ["io.containerd.grpc.v1.cri", "io.containerd.cri.v1.images", "io.containerd.cri.v1.runtime"]
[grpc]
  address = "$SOCK"
EOF

"$BIN/containerd" --config "$RUN/config.toml" >"$RUN/containerd.log" 2>&1 &
CONTAINERD_PID=$!
stop_containerd() {
    kill "$CONTAINERD_PID" 2>/dev/null || true
    wait "$CONTAINERD_PID" 2>/dev/null || true
}
trap stop_containerd EXIT

ctr() {
    "$BIN/ctr" --address "$SOCK" --namespace "$NAMESPACE" "$@"
}

for _ in $(seq 1 60); do
    ctr version >/dev/null 2>&1 && break
    kill -0 "$CONTAINERD_PID" 2>/dev/null || fail "containerd exited: $(tail -3 "$RUN/containerd.log")"
    sleep 1
done
ctr version >/dev/null 2>&1 || fail "containerd did not come up"

# 1. Content: each blob is a regular file named by its sha256. Anything else there (a symlink, a
# directory) is never hashed, so it is removed unchecked: through containerd when it is a content
# entry, then from the directory itself, without following it.
bad=0
if [[ -d "$BLOBS" ]]; then
    while IFS= read -r -d '' path; do
        name="${path##*/}"
        log "content entry $name is not a regular file; removing it"
        ctr content rm "sha256:$name" >/dev/null 2>&1 || true
        rm -rf --one-file-system -- "$path"
        [[ ! -e "$path" && ! -L "$path" ]] || fail "could not remove content entry $name"
        bad=$((bad + 1))
    done < <(find "$BLOBS" -mindepth 1 -maxdepth 1 ! -type f -print0)
    while read -r actual path; do
        expected="${path##*/}"
        if [[ "$actual" != "$expected" ]]; then
            log "content sha256:$expected does not match its name; removing it"
            ctr content rm "sha256:$expected" >/dev/null || fail "could not remove sha256:$expected"
            bad=$((bad + 1))
        fi
    done < <(find "$BLOBS" -maxdepth 1 -type f -print0 | xargs -0 -r -P "$(nproc)" -n 16 sha256sum)
fi

# 2. Image records: one named for a digest (repo@sha256:X) must point at X. Content is checked
# against its name, but a pull by that name would be served by the record's target, whatever it is.
records=0
while read -r name target; do
    [[ "$name" == *@sha256:* && "$target" != "${name##*@}" ]] || continue
    log "image record $name points at $target; removing it"
    ctr images rm "$name" >/dev/null || fail "could not remove image record $name"
    records=$((records + 1))
done < <(ctr images ls | awk 'NR > 1 { print $1, $3 }')

# 3. Container records.
containers=0
while read -r id; do
    [[ -n "$id" ]] || continue
    ctr containers rm "$id" >/dev/null || fail "could not remove container $id"
    containers=$((containers + 1))
done < <(ctr containers ls -q)

# 4. Snapshots, children before parents: remove every snapshot no other one names as its parent,
# until none are left.
removed=0
while :; do
    listing="$(ctr snapshots ls | awk 'NR > 1 { print $1, $2 }')"
    [[ -n "$listing" ]] || break
    leaves="$(awk '{ key[$1] = 1; if ($2 != "") parent[$2] = 1 }
                   END { for (k in key) if (!(k in parent)) print k }' <<<"$listing")"
    [[ -n "$leaves" ]] || fail "snapshots remain but none is removable"
    while read -r key; do
        ctr snapshots rm "$key" >/dev/null || fail "could not remove snapshot $key"
        removed=$((removed + 1))
    done <<<"$leaves"
done

[[ -z "$(ctr snapshots ls | awk 'NR > 1')" ]] || fail "snapshots remain in containerd's metadata"
stop_containerd
trap - EXIT

# With no snapshot left in containerd's metadata, nothing refers to the overlayfs snapshotter's
# own directory: remove it whole (its database and every snapshot directory, including ones an
# earlier containerd left behind). containerd creates it again, empty, when k3s starts it.
rm -rf --one-file-system "$SNAPSHOTTER"
[[ ! -e "$SNAPSHOTTER" ]] || fail "could not remove $SNAPSHOTTER"
rm -rf "$RUN"
log "Removed $bad mismatched blob(s), $records mismatched image record(s), $containers container \
record(s) and $removed snapshot(s)"
