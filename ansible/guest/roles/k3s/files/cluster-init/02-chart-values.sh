#!/bin/bash
# /usr/local/bin/k3s-init-scripts/02-chart-values.sh
# Generates the chart values that only exist at boot, ahead of the first-boot chart install.
#
# A chart that needs such values ships a generator beside its spec:
#   /etc/chutes/charts/values.d/<spec name>.sh   prints chart values (YAML) to stdout
# Each generator's output is written to <generated dir>/<spec name>.yaml on tmpfs, and
# 02-helm-chart-install.sh passes that file to the chart with -f, then removes the directory.
#
# Nothing is generated once the charts are installed (install marker present). A generator
# that fails leaves no file for its chart, which the install treats as fatal.

set -uo pipefail

LOG_FILE="${LOG_FILE:-/var/log/helm-chart-install.log}"
CHARTS_DIR="${CHARTS_DIR:-/etc/chutes/charts}"
MARKER_DIR="${MARKER_DIR:-/var/lib/rancher/k3s/init-markers}"
INSTALL_MARKER="$MARKER_DIR/charts-installed"
GENERATED_VALUES_DIR="${GENERATED_VALUES_DIR:-/run/chart-values}"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"; }

if [ -f "$INSTALL_MARKER" ]; then
    log "Install marker present — no chart values to generate"
    exit 0
fi

rm -rf "$GENERATED_VALUES_DIR"
umask 077
if ! mkdir -p "$GENERATED_VALUES_DIR"; then
    log "could not create $GENERATED_VALUES_DIR — FAILED"
    exit 1
fi

failed=0
for generator in "$CHARTS_DIR"/values.d/*.sh; do
    [ -f "$generator" ] || continue
    name="$(basename "$generator" .sh)"
    out="$GENERATED_VALUES_DIR/$name.yaml"
    if bash "$generator" > "$out.tmp" && [ -s "$out.tmp" ]; then
        mv "$out.tmp" "$out"
        log "[$name] values generated"
    else
        rm -f "$out.tmp"
        log "[$name] values generator FAILED"
        failed=1
    fi
done

exit "$failed"
