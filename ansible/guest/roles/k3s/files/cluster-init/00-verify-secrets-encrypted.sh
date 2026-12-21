#!/bin/bash
# 00-verify-secrets-encrypted.sh — Verify that secrets and configmaps are encrypted at rest.
#
# Runs first in the post-start sequence and is security-critical: any failure powers off the VM.
# k3s-cluster-reset.sh removes the datastore before every boot, so the apiserver writes every
# row through the secretbox provider from the start and there is nothing to re-encrypt. This
# only proves that held.
set -euo pipefail

LOG_FILE="${LOG_FILE:-/var/log/k3s-post-start.log}"
STATE_DB="${STATE_DB:-/var/lib/rancher/k3s/server/db/state.db}"
# Staged into $STAGED_DIR by the k3s-post-start wrapper; /run/chutes is denied to this script
# by sek8s.k3s-init.00-verify-secrets-encrypted. The bare path only resolves when run unconfined.
ENCRYPTION_CONFIG="${ENCRYPTION_CONFIG:-${STAGED_DIR:-/run/chutes}/k3s-encryption-config.yaml}"
K3S_CONFIG="${K3S_CONFIG:-/etc/rancher/k3s/config.yaml}"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] [00-verify-secrets-encrypted] $1" | tee -a "$LOG_FILE"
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

# How long to wait for the first secret row. The datastore is new every boot and k3s writes its
# first secrets shortly after the apiserver starts serving, so this step can run before any exist.
# Must stay below this step's timeout in k3s-post-start.sh.
SECRET_WAIT_SECONDS="${SECRET_WAIT_SECONDS:-120}"

# Every secret and configmap row, including old revisions, tombstones and old_value, must be
# empty or secretbox-sealed; an unsealed row fails at once. The check passes only once at least
# one sealed secret row exists: until then it re-reads every second, and none by the deadline
# means the wrong datastore was read. Exit 0 = sealed, 1 = unsealed row, 2 = no secret row.
status=0
python3 - "$STATE_DB" "$SECRET_WAIT_SECONDS" <<'PYEOF' | while IFS= read -r line; do log "$line"; done || status=$?
import sqlite3, sys, time
SEALED = b"k8s:enc:secretbox:v1:"
db, wait_seconds = sys.argv[1], float(sys.argv[2])
start = time.monotonic()
waiting = False
while True:
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT name, value, old_value FROM kine "
        "WHERE name LIKE '/registry/secrets/%' OR name LIKE '/registry/configmaps/%'"
    ).fetchall()
    conn.close()
    # No detail logged: which resources are unsealed is not for the log.
    if any(v and not bytes(v).startswith(SEALED) for (_, value, old) in rows for v in (value, old)):
        sys.exit(1)
    if any(name.startswith("/registry/secrets/") and value for (name, value, _) in rows):
        if waiting:
            print(f"First secret row written after {time.monotonic() - start:.0f}s", flush=True)
        sys.exit(0)
    if time.monotonic() - start >= wait_seconds:
        sys.exit(2)
    if not waiting:
        print(f"No secret rows yet; waiting up to {wait_seconds:.0f}s for the first", flush=True)
        waiting = True
    time.sleep(1)
PYEOF
case "$status" in
    0) log "Verified: secrets and configmaps encrypted at rest" ;;
    2)
        log "FATAL: no secret rows in $STATE_DB after ${SECRET_WAIT_SECONDS}s; wrong datastore?"
        exit 1
        ;;
    *)
        log "FATAL: secrets/configmaps encryption check failed"
        exit 1
        ;;
esac
