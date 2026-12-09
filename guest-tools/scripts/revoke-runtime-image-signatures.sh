#!/usr/bin/env bash
# Remove every runtime-image signature whose image digest is in no list under
# ansible/guest/runtime-images/, so the admission controller refuses it. Companion to
# sign-runtime-images.sh. The lists are the allowlist: deleting a guest version's file and running
# this removes the signatures of the digests only that version used.
#
# Every manifest in the signature repository is listed, its subject (the signed image digest) is
# read, and each sigstore bundle whose subject is not listed is deleted. Afterwards the referrers
# of each removed subject are read back, and the run fails if any bundle is still there. Uses the
# caller's gcloud login; the repository must be in Artifact Registry.
#
#   SIGNATURE_REPOSITORY=us-central1-docker.pkg.dev/<project>/<repository>/signatures \
#       guest-tools/scripts/revoke-runtime-image-signatures.sh            # print the plan
#   APPLY=1 SIGNATURE_REPOSITORY=... guest-tools/scripts/...              # remove
#
# Environment:
#   SIGNATURE_REPOSITORY  repository the signatures were pushed to, as for sign-runtime-images.sh
#                         (required)
#   RUNTIME_IMAGES_DIR    directory of image lists (default: ansible/guest/runtime-images)
#   APPLY=1               remove the signatures; without it the script only prints the plan
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST_DIR="${RUNTIME_IMAGES_DIR:-${REPO_ROOT}/ansible/guest/runtime-images}"
SIGNATURES="${SIGNATURE_REPOSITORY:-}"
APPLY="${APPLY:-0}"

ENTRY_RE='^[^/]+/[^:@]+:[^:@]+@(sha256:[0-9a-f]{64})$'
DIGEST_RE='^sha256:[0-9a-f]{64}$'
BUNDLE_TYPE='application/vnd.dev.sigstore.bundle.v0.3+json'

die() {
    echo "error: $*" >&2
    exit 1
}

[[ -n "$SIGNATURES" ]] || die "SIGNATURE_REPOSITORY is required"
[[ -d "$LIST_DIR" ]] || die "image list directory not found: $LIST_DIR"
for tool in gcloud crane curl jq; do
    command -v "$tool" >/dev/null || die "$tool not found"
done

declare -A allowed=()
for list in "$LIST_DIR"/*.txt; do
    [[ -r "$list" ]] || continue
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%%#*}"
        line="${line//[[:space:]]/}"
        [[ -z "$line" ]] && continue
        [[ "$line" =~ $ENTRY_RE ]] || die "malformed entry in ${list}: $line"
        allowed["${BASH_REMATCH[1]}"]=1
    done <"$list"
done
[[ ${#allowed[@]} -gt 0 ]] || die "no entries in $LIST_DIR; refusing to remove every signature"

manifests="$(gcloud artifacts docker images list "$SIGNATURES" --include-tags --format=json |
    jq -r '.[].version')" || die "cannot list $SIGNATURES"

# Bundle manifests to delete, and the subjects whose signatures they are.
targets=()
declare -A subjects=()
kept=0
while IFS= read -r manifest; do
    [[ -z "$manifest" ]] && continue
    [[ "$manifest" =~ $DIGEST_RE ]] || die "unexpected manifest digest: $manifest"
    info="$(crane manifest "${SIGNATURES}@${manifest}" |
        jq -r '"\(.artifactType // "-") \(.subject.digest // "-")"')" ||
        die "cannot read ${SIGNATURES}@${manifest}"
    type="${info% *}"
    subject="${info#* }"
    if [[ "$type" != "$BUNDLE_TYPE" || ! "$subject" =~ $DIGEST_RE ]]; then
        echo "skip ${manifest}: not a signature bundle"
    elif [[ -n "${allowed[$subject]+set}" ]]; then
        kept=$((kept + 1))
    else
        echo "remove signature ${manifest} of ${subject}"
        targets+=("$manifest")
        subjects["$subject"]=1
    fi
done <<<"$manifests"

echo "${#targets[@]} signatures to remove, ${kept} kept (${#allowed[@]} listed digests)"
if [[ "$APPLY" != "1" ]]; then
    echo "plan only; nothing removed (set APPLY=1 to remove)"
    exit 0
fi
[[ ${#targets[@]} -gt 0 ]] || exit 0

failed=0
for manifest in "${targets[@]}"; do
    if ! gcloud artifacts docker images delete "${SIGNATURES}@${manifest}" --quiet; then
        echo "error: could not delete ${manifest}" >&2
        failed=1
    fi
done

# Guests find signatures through the referrers API, so that is what is checked.
token="$(gcloud auth print-access-token)" || die "cannot get an access token"
for subject in "${!subjects[@]}"; do
    left="$(curl -fsS -H "Authorization: Bearer ${token}" \
        "https://${SIGNATURES%%/*}/v2/${SIGNATURES#*/}/referrers/${subject}" |
        jq --arg t "$BUNDLE_TYPE" '[.manifests[]? | select(.artifactType == $t)] | length')" ||
        left="unknown"
    if [[ "$left" != "0" ]]; then
        echo "error: ${subject} still has signatures served (${left})" >&2
        failed=1
    fi
done
exit "$failed"
