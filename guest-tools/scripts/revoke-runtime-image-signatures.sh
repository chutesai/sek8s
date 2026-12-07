#!/usr/bin/env bash
# Remove the signatures of runtime-image digests that no supported release uses any more, so the
# admission controller refuses them. Companion to sign-runtime-images.sh.
#
# The digests come from the git history of the image list: every `<image>:<tag>@<digest>` entry
# it has ever held was signed by sign-runtime-images.sh. Those still listed in the working-tree
# list, or in the list at any ref in KEEP_REFS, are kept; the rest have their signature removed
# from the signature repository with `cosign clean --type signature`. Uses the caller's existing
# registry login.
#
#   SIGNATURE_REPOSITORY=<registry>/<repository> KEEP_REFS="v1.5.0" \
#       guest-tools/scripts/revoke-runtime-image-signatures.sh            # print the plan
#   APPLY=1 SIGNATURE_REPOSITORY=... KEEP_REFS=... guest-tools/scripts/...  # remove
#
# Environment:
#   SIGNATURE_REPOSITORY  repository the signatures were pushed to (required)
#   KEEP_REFS             space-separated git refs of supported releases whose listed digests stay
#                         signed, in addition to the working-tree list (default: none)
#   EXTRA_REVOKE          file of further `<image>@<digest>` lines to remove, e.g. digests signed
#                         from list entries that recorded only a tag (default: none)
#   RUNTIME_IMAGES_LIST   image list (default: ansible/guest/runtime-images.txt)
#   APPLY=1               remove the signatures; without it the script only prints the plan
#
# A digest that is both revoked and kept is kept. Every ref in KEEP_REFS must resolve and hold the
# list, so a mistyped release cannot widen the removal.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST="${RUNTIME_IMAGES_LIST:-${REPO_ROOT}/ansible/guest/runtime-images.txt}"
SIGNATURES="${SIGNATURE_REPOSITORY:-}"
KEEP_REFS="${KEEP_REFS:-}"
EXTRA="${EXTRA_REVOKE:-}"
APPLY="${APPLY:-0}"

ENTRY_RE='^([^/]+/[^:@]+):([^:@]+)@(sha256:[0-9a-f]{64})$'
PINNED_RE='^([^/]+/[^:@]+)@(sha256:[0-9a-f]{64})$'

die() {
    echo "error: $*" >&2
    exit 1
}

[[ -n "$SIGNATURES" ]] || die "SIGNATURE_REPOSITORY is required"
[[ -r "$LIST" ]] || die "image list not readable: $LIST"
[[ -z "$EXTRA" || -r "$EXTRA" ]] || die "EXTRA_REVOKE not readable: $EXTRA"
command -v git >/dev/null || die "git not found"
[[ "$APPLY" != "1" ]] || command -v cosign >/dev/null || die "cosign not found"

LIST_DIR="$(cd "$(dirname "$LIST")" && pwd)"
git -C "$LIST_DIR" rev-parse --git-dir >/dev/null 2>&1 || die "$LIST is not in a git repository"
LIST_PATH="$(git -C "$LIST_DIR" ls-files --full-name -- "$(basename "$LIST")")"
[[ -n "$LIST_PATH" ]] || die "$LIST is not tracked by git"

# Print `<image>@<digest>` for every pinned entry of a list read from stdin.
pinned_entries() {
    local line
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line//[[:space:]]/}"
        [[ "$line" =~ $ENTRY_RE ]] && echo "${BASH_REMATCH[1]}@${BASH_REMATCH[3]}"
    done
}

declare -A keep=() revoke=()

while IFS= read -r ref; do keep["$ref"]=1; done < <(pinned_entries <"$LIST")
for ref in $KEEP_REFS; do
    text="$(git -C "$LIST_DIR" show "${ref}:${LIST_PATH}" 2>/dev/null)" ||
        die "KEEP_REFS: ${ref} does not resolve or holds no ${LIST_PATH}"
    while IFS= read -r pinned; do keep["$pinned"]=1; done < <(pinned_entries <<<"$text")
done
[[ ${#keep[@]} -gt 0 ]] || die "nothing to keep; refusing to remove every signature"

while IFS= read -r commit; do
    while IFS= read -r pinned; do revoke["$pinned"]=1; done < <(
        git -C "$LIST_DIR" show "${commit}:${LIST_PATH}" 2>/dev/null | pinned_entries
    )
done < <(git -C "$LIST_DIR" log --all --format=%H -- "$LIST_PATH")

if [[ -n "$EXTRA" ]]; then
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line//[[:space:]]/}"
        [[ -z "$line" ]] && continue
        [[ "$line" =~ $PINNED_RE ]] || die "malformed EXTRA_REVOKE entry: $line"
        revoke["$line"]=1
    done <"$EXTRA"
fi

targets=()
for pinned in "${!revoke[@]}"; do
    [[ -n "${keep[$pinned]+set}" ]] || targets+=("$pinned")
done
if [[ ${#targets[@]} -eq 0 ]]; then
    echo "nothing to remove (${#keep[@]} digests kept)"
    exit 0
fi
mapfile -t targets < <(printf '%s\n' "${targets[@]}" | LC_ALL=C sort)

failed=0
for pinned in "${targets[@]}"; do
    echo "remove signature: ${pinned} (${SIGNATURES})"
    [[ "$APPLY" == "1" ]] || continue
    if ! COSIGN_REPOSITORY="$SIGNATURES" cosign clean --type signature --force "$pinned"; then
        echo "error: could not remove the signature of ${pinned}" >&2
        failed=1
    fi
done
echo "${#targets[@]} signatures to remove, ${#keep[@]} digests kept"
[[ "$APPLY" == "1" ]] || echo "plan only; nothing removed (set APPLY=1 to remove)"
exit "$failed"
