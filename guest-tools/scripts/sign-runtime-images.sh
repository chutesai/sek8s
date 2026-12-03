#!/usr/bin/env bash
# Sign every image in ansible/guest/runtime-images.txt by digest, storing the signatures in a
# separate repository. The images are not copied; guests pull them from their own registries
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
#   DRY_RUN=1             check the list against the registries and print the plan; sign nothing
#
# Each entry is `<registry>/<repository>:<tag>@sha256:<digest>`. Before anything is signed,
# every tag is resolved at its registry and must still be the listed digest.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST="${RUNTIME_IMAGES_LIST:-${REPO_ROOT}/ansible/guest/runtime-images.txt}"
SIGNATURES="${SIGNATURE_REPOSITORY:-}"
DRY_RUN="${DRY_RUN:-0}"

ENTRY_RE='^([^/]+)/([^:@]+):([^:@]+)@(sha256:[0-9a-f]{64})$'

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

# Resolve every tag first so a list that no longer matches a registry signs nothing.
changed=0
for entry in "${entries[@]}"; do
    [[ "$entry" =~ $ENTRY_RE ]]
    name="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
    tag="${BASH_REMATCH[3]}" digest="${BASH_REMATCH[4]}"
    current="$(crane digest "${name}:${tag}")" || die "cannot resolve ${name}:${tag}"
    if [[ "$current" != "$digest" ]]; then
        echo "changed: ${name}:${tag} is ${current}, list has ${digest}" >&2
        changed=$((changed + 1))
    fi
done
[[ "$changed" -eq 0 ]] || die "${changed} entries differ from their registry; update the list"

for entry in "${entries[@]}"; do
    [[ "$entry" =~ $ENTRY_RE ]]
    image="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}@${BASH_REMATCH[4]}"
    echo "${image} -> ${SIGNATURES}"
    [[ "$DRY_RUN" == "1" ]] && continue
    COSIGN_REPOSITORY="$SIGNATURES" cosign sign --yes --key "$COSIGN_PRIVATE_KEY" \
        -a "org=chutes.ai" "$image"
done
echo "${#entries[@]} images processed"
