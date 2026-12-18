#!/usr/bin/env bash
# Sign every image in ansible/guest/runtime-images/*.txt (one list per supported guest version),
# storing the signatures in a separate repository. Each entry records the digest its tag named when it was reviewed; that digest is
# what gets signed, and only if the tag still resolves to it at its registry. The images are not
# copied; guests pull them from their own registries and the admission controller looks the
# signature up in that repository.
# Uses the caller's existing registry login and signing key.
#
#   SIGNATURE_REPOSITORY=<registry>/<repository> COSIGN_PRIVATE_KEY=/path/cosign.key \
#       guest-tools/scripts/sign-runtime-images.sh
#
# Environment:
#   SIGNATURE_REPOSITORY  repository the signatures are pushed to (required)
#   COSIGN_PRIVATE_KEY    signing key passed to `cosign sign --key` (required unless DRY_RUN=1)
#   COSIGN_PASSWORD       the key's password; asked for once on the terminal when unset
#   RUNTIME_IMAGES_DIR    directory of image lists (default: ansible/guest/runtime-images)
#   DRY_RUN=1             resolve the tags, check them and print the plan; sign nothing
#
# Each entry is `<registry>/<repository>:<tag>@sha256:<digest>`. Every tag is resolved and
# compared before anything is signed; any tag that names another digest stops the run, and the
# output lists what it resolves to now so the file can be updated through review.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST_DIR="${RUNTIME_IMAGES_DIR:-${REPO_ROOT}/ansible/guest/runtime-images}"
SIGNATURES="${SIGNATURE_REPOSITORY:-}"
DRY_RUN="${DRY_RUN:-0}"

ENTRY_RE='^([^/]+)/([^:@]+):([^:@]+)@(sha256:[0-9a-f]{64})$'
DIGEST_RE='^sha256:[0-9a-f]{64}$'

die() {
    echo "error: $*" >&2
    exit 1
}

[[ -n "$SIGNATURES" ]] || die "SIGNATURE_REPOSITORY is required"
[[ -d "$LIST_DIR" ]] || die "image list directory not found: $LIST_DIR"
command -v crane >/dev/null || die "crane not found"
if [[ "$DRY_RUN" != "1" ]]; then
    [[ -n "${COSIGN_PRIVATE_KEY:-}" ]] || die "COSIGN_PRIVATE_KEY is required"
    command -v cosign >/dev/null || die "cosign not found"
    # cosign reads the password from COSIGN_PASSWORD; asked for once here so it is entered
    # once per run, not once per image. An empty value is a valid password, so only an unset
    # variable is asked for.
    if [[ -z "${COSIGN_PASSWORD+set}" ]]; then
        [[ -t 0 ]] || die "COSIGN_PASSWORD is required when not run from a terminal"
        read -rs -p "Password for ${COSIGN_PRIVATE_KEY}: " COSIGN_PASSWORD
        echo >&2
    fi
    export COSIGN_PASSWORD
fi

# An entry listed for several guest versions is signed once.
entries=()
declare -A seen=()
for list in "$LIST_DIR"/*.txt; do
    [[ -r "$list" ]] || continue
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line//[[:space:]]/}"
        [[ -z "$line" ]] && continue
        [[ "$line" =~ $ENTRY_RE ]] || die "malformed entry in ${list}: $line"
        [[ -n "${seen[$line]+set}" ]] && continue
        seen["$line"]=1
        entries+=("$line")
    done <"$list"
done
[[ ${#entries[@]} -gt 0 ]] || die "no entries in $LIST_DIR"

# Resolve and compare every tag first, so a list with an unresolvable or moved entry signs nothing.
moved=0
for entry in "${entries[@]}"; do
    tagged="${entry%@*}"
    recorded="${entry##*@}"
    digest="$(crane digest "$tagged")" || die "cannot resolve ${tagged}"
    [[ "$digest" =~ $DIGEST_RE ]] || die "unexpected digest for ${tagged}: ${digest}"
    if [[ "$digest" != "$recorded" ]]; then
        echo "error: ${tagged} resolves to ${digest}, not the recorded ${recorded}" >&2
        moved=1
    fi
done
[[ "$moved" -eq 0 ]] || die "tags no longer match their recorded digests; nothing was signed"

for entry in "${entries[@]}"; do
    tagged="${entry%@*}"
    image="${tagged%:*}@${entry##*@}"
    echo "${tagged} = ${entry##*@} -> ${SIGNATURES}"
    [[ "$DRY_RUN" == "1" ]] && continue
    COSIGN_REPOSITORY="$SIGNATURES" cosign sign --yes --key "$COSIGN_PRIVATE_KEY" \
        -a "org=chutes.ai" "$image"
done
echo "${#entries[@]} images processed"
