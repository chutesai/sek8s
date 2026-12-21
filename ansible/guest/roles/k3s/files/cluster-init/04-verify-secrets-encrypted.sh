#!/bin/bash
# 04-verify-secrets-encrypted.sh — Verify that secrets and configmaps are encrypted at rest.
#
# Security-critical: any failure powers off the VM. k3s-cluster-reset.sh removes the datastore
# before every boot, so the apiserver writes every row through the secretbox provider from the
# start and there is nothing to re-encrypt. This only proves that held.
#
# Runs after the 02/03 scripts, which write Secrets through the API (helm releases, miner and
# validator credentials), so the datastore has Secret rows to check. Run before them, a fresh
# datastore can have none yet.
set -euo pipefail

LOG_FILE="${LOG_FILE:-/var/log/k3s-post-start.log}"
STATE_DB="${STATE_DB:-/var/lib/rancher/k3s/server/db/state.db}"
# Staged into $STAGED_DIR by the k3s-post-start wrapper; /run/chutes is denied to this script
# by sek8s.k3s-init.04-verify-secrets-encrypted. The bare path only resolves when run unconfined.
ENCRYPTION_CONFIG="${ENCRYPTION_CONFIG:-${STAGED_DIR:-/run/chutes}/k3s-encryption-config.yaml}"
K3S_CONFIG="${K3S_CONFIG:-/etc/rancher/k3s/config.yaml}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [04-verify-secrets-encrypted] $1" | tee -a "$LOG_FILE"
}

if ! grep -q "encryption-provider-config" "$K3S_CONFIG" 2>/dev/null; then
    log "FATAL: no encryption-provider-config in $K3S_CONFIG"
    exit 1
fi
if ! grep -q "secretbox" "$ENCRYPTION_CONFIG" 2>/dev/null; then
    log "FATAL: $ENCRYPTION_CONFIG is missing or has no secretbox provider"
    exit 1
fi
if [[ ! -f "$STATE_DB" ]]; then
    log "FATAL: $STATE_DB not found"
    exit 1
fi

# Every secret and configmap row, including old revisions, tombstones and old_value, must be
# empty or secretbox-sealed. No secret rows at all means the wrong datastore was read.
if ! python3 - "$STATE_DB" <<'PYEOF'
import sqlite3, sys
SEALED = b"k8s:enc:secretbox:v1:"
conn = sqlite3.connect(sys.argv[1])
rows = conn.execute(
    "SELECT name, value, old_value FROM kine "
    "WHERE name LIKE '/registry/secrets/%' OR name LIKE '/registry/configmaps/%'"
).fetchall()
conn.close()
unsealed = any(
    v and not bytes(v).startswith(SEALED) for (_, value, old) in rows for v in (value, old)
)
has_secret = any(name.startswith("/registry/secrets/") for (name, _, _) in rows)
# No detail logged: which resources are unsealed is not for the log.
sys.exit(1 if unsealed or not has_secret else 0)
PYEOF
then
    log "FATAL: secrets/configmaps encryption check failed"
    exit 1
fi
log "Verified: secrets and configmaps encrypted at rest"
