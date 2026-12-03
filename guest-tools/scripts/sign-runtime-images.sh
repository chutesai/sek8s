#!/usr/bin/env bash
# Sign every image in ansible/guest/runtime-images.txt, storing the signatures in a separate
# repository. Each tag is resolved at its registry and the digest it currently names is signed. The images are not copied; guests pull them from their own registries
# and the admission controller looks the signature up in that repository.
# Uses the caller's existing registry login and signing key.
#
#   SIGNATURE_REPOSITORY=<registry>/<repository> COSIGN_PRIVATE_KEY=/path/cosign.key \
#       guest-tools/scripts/sign-runtime-images.sh
#
# Environment:
#   SIGNATURE_REPOSITORY  repository the signatures are pushed to (required)
#   COSIGN_PRIVATE_KEY    signing key passed to `cosign sign --key` (required unless DRY_RUN=1)
#   RUNTIME_IMAGES_LIST   image list (default: ansible/guest/runtime-images.txt)
#   DRY_RUN=1             resolve the tags and print the plan; sign nothing
#
# Each entry is `<registry>/<repository>:<tag>`. Every tag is resolved before anything is signed,
# and the output lists the digest signed for each one.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST="${RUNTIME_IMAGES_LIST:-${REPO_ROOT}/ansible/guest/runtime-images.txt}"
SIGNATURES="${SIGNATURE_REPOSITORY:-}"
DRY_RUN="${DRY_RUN:-0}"

ENTRY_RE='^([^/]+)/([^:@]+):([^:@]+)$'
DIGEST_RE='^sha256:[0-9a-f]{64}$'

die() {
    echo "error: $*" >&2
    exit 1
}

[[ -n "$SIGNATURES" ]] || die "SIGNATURE_REPOSITORY is required"
[[ -r "$LIST" ]] || die "image list not readable: $LIST"
command -v crane >/dev/null || die "crane not found"
if [[ "$DRY_RUN" != "1" ]]; then
    [[ -n "${COSIGN_PRIVATE_KEY:-}" ]] || die "COSIGN_PRIVATE_KEY is required"
    command -v cosign >/dev/null || die "cosign not found"
fi

entries=()
while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line//[[:space:]]/}"
    [[ -z "$line" ]] && continue
    [[ "$line" =~ $ENTRY_RE ]] || die "malformed entry: $line"
    entries+=("$line")
done <"$LIST"
[[ ${#entries[@]} -gt 0 ]] || die "no entries in $LIST"

# Resolve every tag first so a list with an unresolvable entry signs nothing.
digests=()
for entry in "${entries[@]}"; do
    digest="$(crane digest "$entry")" || die "cannot resolve ${entry}"
    [[ "$digest" =~ $DIGEST_RE ]] || die "unexpected digest for ${entry}: ${digest}"
    digests+=("$digest")
done

for i in "${!entries[@]}"; do
    entry="${entries[$i]}"
    image="${entry%:*}@${digests[$i]}"
    echo "${entry} = ${digests[$i]} -> ${SIGNATURES}"
    [[ "$DRY_RUN" == "1" ]] && continue
    COSIGN_REPOSITORY="$SIGNATURES" cosign sign --yes --key "$COSIGN_PRIVATE_KEY" \
        -a "org=chutes.ai" "$image"
done
echo "${#entries[@]} images processed"
