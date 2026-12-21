#!/usr/bin/env bash
# archive-image.sh — Copy a published guest image set into <bucket>/archive/<version>/.
#
# publish-image.sh archives each release as it publishes it. This covers sets that are already
# in the bucket: the live set before a release replaces it, or a set left under an older layout.
#
#   archive-image.sh                                  # the live tdx-guest.* set (version from its manifest)
#   archive-image.sh --from tdx-guest-1.4.0/tdx-guest --version 1.4.0 --delete-source
#   archive-image.sh --from tdx-guest-1.3.0 --version 1.3.0 --delete-source
#
# --from names the set by the object key its files share before the extension:
#   <from>.qcow2  <from>.vmlinuz  <from>.initrd  <from>.cmdline  <from>.manifest.json
#     -> archive/<version>/tdx-guest.{qcow2,vmlinuz,initrd,cmdline,manifest.json}
# A set with a manifest must have all four artifacts. A set without one (pre-1.4.0) is archived
# as whatever of the four exists, and must at least have its qcow2.
#
# Files are downloaded with aria2c from vm.chutes.ai, which serves the bucket, and uploaded
# again with rclone: R2's server-side copy of a multi-GB object is slower than that. With a
# manifest, every artifact is checked against its sha256 before upload, and the manifest's
# version must match --version. The guest firmware hashes in the manifest are not checked:
# they describe the chutes-cvm the set was built with, not the set.
#
# Downloads go to guest-tools/image/archive/<version>/ and are removed once the upload is
# verified; after a failure they stay there.
#
# Nothing is deleted unless --delete-source is given, and then only after every archived object
# is on R2 with the downloaded size. The live set cannot be deleted this way.
#
# rclone remote "r2" must be configured. If the rclone config is password protected, export
# RCLONE_CONFIG_PASS (otherwise rclone prompts on each call).
#
# Usage: archive-image.sh [--from <key>] [--version <ver>] [--delete-source]
#                         [--bucket r2:chutes-tdx]

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BASE_URL="https://vm.chutes.ai"
LIVE="tdx-guest"
FROM="$LIVE"
VERSION=""
DELETE_SOURCE=false
BUCKET="r2:chutes-tdx"
EXTS=(qcow2 vmlinuz initrd cmdline)

while [ $# -gt 0 ]; do
    case "$1" in
        --from) FROM="${2%.qcow2}"; shift 2 ;;
        --version) VERSION="$2"; shift 2 ;;
        --delete-source) DELETE_SOURCE=true; shift ;;
        --bucket) BUCKET="$2"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

for tool in rclone aria2c python3; do
    command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: $tool not found" >&2; exit 1; }
done
if [ "$DELETE_SOURCE" = true ] && [ "$FROM" = "$LIVE" ]; then
    echo "ERROR: --delete-source would delete the live set; it only applies to --from <old key>" >&2
    exit 2
fi

# Size of every file directly under a bucket directory, as "<name> <size>" lines. A listing
# error is fatal, so a failed call is never mistaken for a missing file.
list_sizes() {
    local dir="$1" json
    json=$(rclone lsjson --files-only "$BUCKET/$dir") || {
        echo "ERROR: could not list $BUCKET/$dir" >&2
        exit 1
    }
    python3 -c 'import json, sys
for o in json.loads(sys.argv[1]):
    print(o["Name"], o["Size"])' "$json"
}

size_of() {  # <name> <listing>
    awk -v n="$1" '$1 == n { print $2 }' <<< "$2"
}

src_dir=""
src_name="$FROM"
if [[ "$FROM" == */* ]]; then
    src_dir="${FROM%/*}"
    src_name="${FROM##*/}"
fi
src_listing=$(list_sizes "$src_dir")

# Which source objects exist, as "<ext> <source key> <archive name> <size>".
objects=()
has_manifest=false
manifest_size=$(size_of "$src_name.manifest.json" "$src_listing")
[ -n "$manifest_size" ] && has_manifest=true
for ext in "${EXTS[@]}"; do
    size=$(size_of "$src_name.$ext" "$src_listing")
    if [ -z "$size" ]; then
        if [ "$has_manifest" = true ] || [ "$ext" = qcow2 ]; then
            echo "ERROR: $BUCKET/$FROM.$ext not found" >&2
            exit 1
        fi
        continue
    fi
    objects+=("$ext $FROM.$ext tdx-guest.$ext $size")
done
# The manifest goes last everywhere, so it never advertises a set that is not all there.
[ "$has_manifest" = true ] && objects+=("manifest $FROM.manifest.json tdx-guest.manifest.json $manifest_size")

WORK_DIR=""
download() {  # <key> <local name>
    aria2c -x 16 -s 16 -k 1M --allow-overwrite=true --console-log-level=warn \
        -d "$WORK_DIR" -o "$2" "$BASE_URL/$1" || {
        echo "ERROR: download failed for $BASE_URL/$1" >&2
        exit 1
    }
}

if [ "$has_manifest" = true ]; then
    manifest_version=$(rclone cat "$BUCKET/$FROM.manifest.json" | python3 -c \
        'import json, sys; print(json.load(sys.stdin).get("version") or "")') || {
        echo "ERROR: could not read $BUCKET/$FROM.manifest.json" >&2
        exit 1
    }
    if [ -z "$VERSION" ]; then
        VERSION="$manifest_version"
    elif [ "$manifest_version" != "$VERSION" ]; then
        echo "ERROR: $FROM.manifest.json is version '$manifest_version', not $VERSION" >&2
        exit 1
    fi
fi
[ -n "$VERSION" ] || { echo "ERROR: --version is required for a set without a manifest" >&2; exit 2; }
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "ERROR: bad version '$VERSION'" >&2; exit 2; }

DEST="archive/$VERSION"
# An absent prefix lists as empty, so this is empty for a version not yet archived.
dest_listing=$(list_sizes "$DEST")

echo "Archiving $BUCKET/$FROM.* -> $BUCKET/$DEST/"
already=true
for entry in "${objects[@]}"; do
    read -r _ _ name size <<< "$entry"
    [ "$(size_of "$name" "$dest_listing")" = "$size" ] || already=false
done

if [ "$already" = true ]; then
    echo "✓ $DEST already holds every object at the source size; nothing to upload"
else
    [ -z "$dest_listing" ] || {
        echo "ERROR: $BUCKET/$DEST/ exists but does not match the source; inspect it by hand" >&2
        exit 1
    }
    WORK_DIR="$REPO_ROOT/guest-tools/image/archive/$VERSION"
    mkdir -p "$WORK_DIR"
    for entry in "${objects[@]}"; do
        read -r ext key name size <<< "$entry"
        # The image-set reader looks for manifest.json beside the qcow2.
        local_name="$name"
        [ "$ext" = manifest ] && local_name="manifest.json"
        echo "==> $BASE_URL/$key"
        download "$key" "$local_name"
        actual=$(stat -c %s "$WORK_DIR/$local_name")
        [ "$actual" = "$size" ] || {
            echo "ERROR: $key downloaded as $actual bytes, bucket lists $size" >&2
            exit 1
        }
    done

    if [ "$has_manifest" = true ]; then
        echo "Verifying the set against its manifest (sha256 of every artifact)..."
        PYTHONPATH="$REPO_ROOT/src/chutes-cvm" python3 - "$WORK_DIR" <<'PYEOF'
import sys
from chutes_cvm.guest.image_set import ImageSet

image = ImageSet.from_dir(sys.argv[1])
problems = [
    p
    for a in (image.qcow2, image.vmlinuz, image.initrd, image.cmdline)
    for p in a.problems(full=True)
]
if problems:
    sys.exit("ERROR: image set does not match its manifest:\n  " + "\n  ".join(problems))
PYEOF
    fi

    UPLOAD_CONCURRENCY="${RCLONE_UPLOAD_CONCURRENCY:-16}"
    for entry in "${objects[@]}"; do
        read -r ext _ name _ <<< "$entry"
        local_name="$name"
        [ "$ext" = manifest ] && local_name="manifest.json"
        echo "==> $BUCKET/$DEST/$name"
        rclone copyto --progress --s3-chunk-size 64M --transfers 4 \
            --s3-upload-concurrency "$UPLOAD_CONCURRENCY" "$WORK_DIR/$local_name" "$BUCKET/$DEST/$name"
    done

    dest_listing=$(list_sizes "$DEST")
    for entry in "${objects[@]}"; do
        read -r _ _ name size <<< "$entry"
        [ "$(size_of "$name" "$dest_listing")" = "$size" ] || {
            echo "ERROR: $BUCKET/$DEST/$name is not on R2 at $size bytes after upload" >&2
            exit 1
        }
    done
    # Kept on any earlier failure, for inspection or a retry without the download.
    rm -f "$WORK_DIR"/tdx-guest.* "$WORK_DIR"/manifest.json
    rmdir "$WORK_DIR" 2>/dev/null || true
    echo "✓ Archived $VERSION to $BUCKET/$DEST/"
fi

if [ "$DELETE_SOURCE" = true ]; then
    for entry in "${objects[@]}"; do
        read -r _ key _ _ <<< "$entry"
        echo "==> deleting $BUCKET/$key"
        rclone deletefile "$BUCKET/$key"
    done
    echo "✓ Deleted the source objects under $BUCKET/$FROM.*"
fi
