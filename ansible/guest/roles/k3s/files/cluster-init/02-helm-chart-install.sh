#!/bin/bash
# /usr/local/bin/k3s-init-scripts/02-helm-chart-install.sh
# Installs the measured charts at boot.
#
# The cluster starts empty on every boot (k3s-cluster-reset.sh), so each boot begins with no
# chart releases. When the install marker is absent, every chart spec in /etc/chutes/charts is
# installed from its baked archive, in file-name order (the specs carry a numeric prefix: a
# chart comes after the charts whose namespaces it uses), and the marker is written once all of
# them are in. A later run in the same boot finds the marker and leaves the releases to
# 04-helm-chart-upgrade.sh, which treats a missing release as fatal.
#
# Same rules as the reconciler: CHART is an absolute archive path in the image, VERSION is
# pinned, VERIFY is honoured, no Helm repo call is made, and every chart is fatal — a node
# either installs the measured charts or powers off.
#
# Values that only exist at boot are generated beforehand by 02-chart-values.sh, one optional
# file per chart spec name; a chart with a generated file gets it passed with -f. A chart that
# ships a generator but has no generated file is not installed. The generated directory is
# removed when this script exits.
#
# Each installed chart gets the reconciler's spec marker, so the reconciler sees an unchanged
# spec on the same boot and does not upgrade what was just installed.

set -uo pipefail

INSTALL_ATTEMPTS="${INSTALL_ATTEMPTS:-3}"
# Longer than the admission controller caches a cosign "unavailable" result (30s), so a retry
# verifies again instead of reading the cached refusal.
INSTALL_RETRY_DELAY="${INSTALL_RETRY_DELAY:-35}"
LOG_FILE="${LOG_FILE:-/var/log/helm-chart-install.log}"
CHARTS_DIR="${CHARTS_DIR:-/etc/chutes/charts}"
MARKER_DIR="${MARKER_DIR:-/var/lib/rancher/k3s/init-markers}"
MARKERS_DIR="${MARKERS_DIR:-$MARKER_DIR/charts}"
INSTALL_MARKER="$MARKER_DIR/charts-installed"
# k3s-post-start stages the keyring into this script's own directory (STAGED_DIR).
KEYRING_FILE="${STAGED_DIR:+$STAGED_DIR/helm-pubkey.gpg}"
KEYRING_FILE="${KEYRING_FILE:-/run/chutes/signing-keys/helm-pubkey.gpg}"
KUBECONFIG="${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
export KUBECONFIG

GENERATED_VALUES_DIR="${GENERATED_VALUES_DIR:-/run/chart-values}"
REMOVE_GENERATED_VALUES=""
cleanup() { [ -n "$REMOVE_GENERATED_VALUES" ] && rm -rf "$GENERATED_VALUES_DIR"; }
trap cleanup EXIT

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"; }

# Pod creation during an install goes through the admission webhook.
WEBHOOK_WAIT_ATTEMPTS="${WEBHOOK_WAIT_ATTEMPTS:-30}"
WEBHOOK_WAIT_DELAY="${WEBHOOK_WAIT_DELAY:-2}"

# 0 when the API server has both admission webhook configurations, each webhook with a caBundle
# and a loopback URL, and the validating one failing closed. The image's manifests carry a
# placeholder that is not valid base64, so a configuration exists with a caBundle only once
# generate-admission-cert has put this boot's CA in it and k3s has applied it.
webhooks_registered() {
    local validating mutating
    validating=$(kubectl get validatingwebhookconfiguration admission-controller-webhook -o json 2>/dev/null) || return 1
    mutating=$(kubectl get mutatingwebhookconfiguration admission-controller-mutator -o json 2>/dev/null) || return 1
    jq -en --argjson v "$validating" --argjson m "$mutating" '
        def served: (.webhooks | length) > 0
            and all(.webhooks[]; (.clientConfig.caBundle // "") != ""
                and ((.clientConfig.url // "") | startswith("https://127.0.0.1:")));
        ($v | served and all(.webhooks[]; .failurePolicy == "Fail")) and ($m | served)
    ' >/dev/null 2>&1
}

# Charts install pods and the next steps mint the miner and validator credentials, so both wait
# until admission is serving and registered; either missing is fatal.
wait_for_admission_webhook() {
    local n=0
    log "Waiting for admission webhook readiness..."
    until curl -sfk -o /dev/null "https://127.0.0.1:8443/health" 2>/dev/null; do
        n=$((n + 1))
        [ "$n" -lt "$WEBHOOK_WAIT_ATTEMPTS" ] || fail_closed "admission webhook not ready"
        sleep "$WEBHOOK_WAIT_DELAY"
    done
    log "Admission webhook is ready"
    n=0
    until webhooks_registered; do
        n=$((n + 1))
        [ "$n" -lt "$WEBHOOK_WAIT_ATTEMPTS" ] || fail_closed "admission webhook configurations not registered"
        sleep "$WEBHOOK_WAIT_DELAY"
    done
    log "Admission webhook configurations are registered"
}

# install_chart <conf>: 0 = installed and spec marker written, 1 = FAILED.
install_chart() {
    local conf="$1"
    local name
    name="$(basename "$conf" .conf)"

    RELEASE="" NAMESPACE="" CHART="" VERSION="" HELM_SET="" EXTRA_FLAGS=""
    REUSE_VALUES="" VERIFY=""
    # shellcheck source=/dev/null
    source "$conf"

    if [ -z "$RELEASE" ] || [ -z "$NAMESPACE" ] || [ -z "$CHART" ]; then
        log "[$name] missing RELEASE/NAMESPACE/CHART in measured conf — FAILED"
        return 1
    fi
    if [ -z "$VERSION" ]; then
        log "[$name] VERSION is required (pinned for reproducibility) — refusing to install"
        return 1
    fi
    if [[ "$CHART" != /* ]]; then
        log "[$name] CHART '$CHART' is not an absolute archive path — refusing to install"
        return 1
    fi
    if [ ! -f "$CHART" ]; then
        log "[$name] chart archive $CHART is missing — FAILED"
        return 1
    fi
    if [ -n "$VERIFY" ] && [ ! -f "$KEYRING_FILE" ]; then
        log "[$name] VERIFY set but keyring missing at $KEYRING_FILE — FAILED"
        return 1
    fi

    local values_file="$CHARTS_DIR/values/$name.yaml"
    local args=(upgrade --install "$RELEASE" "$CHART" --namespace "$NAMESPACE"
        --create-namespace --version "$VERSION" --kubeconfig="$KUBECONFIG")
    [ -n "$VERIFY" ] && args+=(--verify --keyring "$KEYRING_FILE")
    [ -f "$values_file" ] && args+=(-f "$values_file")
    local generated="$GENERATED_VALUES_DIR/$name.yaml"
    if [ -f "$generated" ]; then
        args+=(-f "$generated")
    elif [ -f "$CHARTS_DIR/values.d/$name.sh" ]; then
        log "[$name] has a values generator but no generated values at $generated — FAILED"
        return 1
    fi
    local kv
    for kv in $HELM_SET; do args+=(--set "$kv"); done
    # shellcheck disable=SC2206
    [ -n "$EXTRA_FLAGS" ] && args+=($EXTRA_FLAGS)

    log "[$name] installing (version=$VERSION) into namespace $NAMESPACE"
    if ! helm "${args[@]}"; then
        log "[$name] helm install FAILED"
        return 1
    fi

    # The reconciler's change trigger for this spec (keep in step with 04-helm-chart-upgrade.sh).
    local spec_hash
    spec_hash="$( { cat "$conf"; [ -f "$values_file" ] && cat "$values_file"; \
        sha256sum < "$CHART"; } 2>/dev/null \
        | sha256sum | awk '{print $1}')"
    mkdir -p "$MARKERS_DIR"
    printf '%s\n' "$spec_hash" > "$MARKERS_DIR/$name"
    log "[$name] installed; spec marker written"
    return 0
}

# K3S_POST_START_DEBUG comes from k3s-post-start's 10-debug.conf drop-in. On a debug build the
# script exits non-zero instead, and k3s-post-start keeps the VM up for diagnosis.
fail_closed() {
    echo "CHART-INSTALL-FAILED: $1" > /dev/kmsg 2>/dev/null || true
    if [ "${K3S_POST_START_DEBUG:-false}" = "true" ]; then
        log "FATAL: $1 — DEBUG BUILD: not powering off (production powers the VM off here)"
        exit 1
    fi
    log "FATAL: $1 — powering off VM"
    poweroff -f
    exit 1  # in case poweroff is async, never continue past a fatal failure
}

main() {
    if [ -f "$INSTALL_MARKER" ]; then
        log "Install marker present — charts were installed earlier in this boot"
        exit 0
    fi
    if [ ! -d "$CHARTS_DIR" ]; then
        log "No charts directory at $CHARTS_DIR, nothing to do"
        exit 0
    fi

    REMOVE_GENERATED_VALUES=1
    wait_for_admission_webhook

    local conf name attempt ok
    for conf in "$CHARTS_DIR"/*.conf; do
        [ -f "$conf" ] || continue
        name="$(basename "$conf" .conf)"
        log "--- Installing chart: $name ---"
        ok=0
        for ((attempt = 1; attempt <= INSTALL_ATTEMPTS; attempt++)); do
            if install_chart "$conf"; then
                ok=1
                break
            fi
            log "[$name] install attempt $attempt/$INSTALL_ATTEMPTS failed"
            [ "$attempt" -lt "$INSTALL_ATTEMPTS" ] && sleep "$INSTALL_RETRY_DELAY"
        done
        [ "$ok" -eq 1 ] || fail_closed "chart $name failed to install after $INSTALL_ATTEMPTS attempts"
    done

    mkdir -p "$MARKER_DIR"
    date -u '+%Y-%m-%dT%H:%M:%SZ' > "$INSTALL_MARKER"
    log "Chart install complete — install marker written"
    exit 0
}

main "$@"
