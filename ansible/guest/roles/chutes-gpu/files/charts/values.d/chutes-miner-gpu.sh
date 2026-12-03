#!/bin/bash
# Per-boot values for the Chutes miner GPU chart, printed to stdout as chart values.
# Run by 02-chart-values.sh before the first-boot chart install.
#
# Carries the miner credentials from the config volume, so the chart creates its credentials
# secret with the real values. 03-k3s-miner-credentials.sh keeps that secret current afterwards.
set -euo pipefail

CREDENTIALS_DIR="${CREDENTIALS_DIR:-/var/config}"

if [ -f "$CREDENTIALS_DIR/miner-private-key" ] && [ ! -f "$CREDENTIALS_DIR/miner-seed" ]; then
    key_name=privateKey key_file=miner-private-key
elif [ -f "$CREDENTIALS_DIR/miner-seed" ] && [ ! -f "$CREDENTIALS_DIR/miner-private-key" ]; then
    key_name=secretSeed key_file=miner-seed
else
    echo "expected exactly one of miner-seed / miner-private-key in $CREDENTIALS_DIR" >&2
    exit 1
fi
if [ ! -f "$CREDENTIALS_DIR/miner-ss58" ]; then
    echo "miner-ss58 missing in $CREDENTIALS_DIR" >&2
    exit 1
fi

# JSON is valid YAML; jq handles the quoting.
jq -n --arg ss58 "$(cat "$CREDENTIALS_DIR/miner-ss58")" \
    --arg key "$(cat "$CREDENTIALS_DIR/$key_file")" --arg name "$key_name" \
    '{minerCredentials: {ss58Address: $ss58, ($name): $key}}'
