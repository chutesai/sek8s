#!/bin/bash
# setup-cache.sh - Set up HF cache dir for pod use (e.g. model weights)
# Creates /var/snap/cache with 1000:1000 (tdx on VM; matches runAsUser/runAsGroup in pod specs).
# system-manager gets write access through its primary group tdx (GID 1000). Directories are
# group-writable with the setgid bit; nothing is accessible to other users.
# All operations are idempotent: safe to run on reboot with an existing cache (mkdir -p, chown, chmod).
# On failure (e.g. /var/snap not mounted) the script shuts down the VM immediately; service also has OnFailure=poweroff.target.
set -euo pipefail

LOG_TAG="setup-cache"

log() {
    echo "$1"
    logger -t "$LOG_TAG" "$1" 2>/dev/null || true
}

log_error() {
    echo "ERROR: $1" >&2
    logger -t "$LOG_TAG" -p user.err "ERROR: $1" 2>/dev/null || true
}

# UID:GID for pod/container access (must match runAsUser/runAsGroup in pod spec). On VM this is tdx.
SNAP_OWNER="1000:1000"
# system-manager's uid, pinned in the system-manager role (its primary group is tdx/1000).
# Numeric on purpose: chown by NAME would have to resolve /etc/passwd + /etc/group +
# /etc/nsswitch.conf, which sek8s.setup-cache does not grant, and widening that profile on a
# poweroff-on-failure path to buy an indirection that must never vary is a bad trade.
XDG_CACHE_OWNER="10150:1000"
SNAP_CACHE="/var/snap/cache"

# Ensure HF cache volume is mounted (without it we don't have enough room for model weights)
if ! mountpoint -q /var/snap; then
    log_error "/var/snap is not mounted, cannot set up cache"
    log_error "Shutting down immediately to prevent boot without HF cache"
    sync
    shutdown -h now
    exit 1
fi

# The unit logs to the console, which lands in the host's serial log -- and the host is untrusted.
# So coreutils stderr must not reach it: an error from the recursive calls below names paths under
# the cache, i.e. which models are cached, which the encrypted volume otherwise keeps from the
# host. Detail goes to the journal via logger; the console gets a fixed string naming the step,
# which is the part that actually identifies the fault.
run_step() {
    step_err=$("${@:2}" 2>&1) || {
        logger -t "$LOG_TAG" -p user.err "$1 failed: $step_err" 2>/dev/null || true
        log_error "$1 failed (detail in journal)"
        return 1
    }
}

# Create snap cache dir: 1000:1000 (tdx) so pods can use it; owner and group (tdx) can write,
# and system-manager's primary group is tdx.
run_step "cache dir create" mkdir -p "$SNAP_CACHE"
# chmod first: it repairs each directory's mode on the pre-order visit, so the walk can descend
# into pod-created entries. chown cannot repair anything, so running it first makes an
# unreadable directory abort the script (set -e) and OnFailure=poweroff.target bricks the VM.
# Symbolic, so one pass suits directories and files: X adds search permission to directories
# and leaves a file executable only if it already was; other users get nothing. A directory's
# setgid bit is kept, and directories created under the root inherit it.
run_step "cache tree chmod" chmod -R u=rwX,g=rwX,o= "$SNAP_CACHE"
run_step "cache dir chmod" chmod 2770 "$SNAP_CACHE"
run_step "cache tree chown" chown -R "$SNAP_OWNER" "$SNAP_CACHE"

# system-manager's XDG cache. Created HERE, and deliberately not from system-manager's own
# ExecStartPre: that ran `+/bin/bash -c 'install -d ...'`, and the `+` prefix makes systemd skip
# AppArmorProfile=, so bash auto-attached sek8s.deny-sensitive-default (bash is in
# @{confined_bins}) and was denied /var/snap/cache/** — EACCES on prod only, since debug builds
# load the profile in complain mode. This script already runs as root under sek8s.setup-cache,
# which grants the cache tree plus CAP_CHOWN/FOWNER/FSETID, and is ordered after var-snap.mount
# and before system-manager. Uses mkdir/chown/chmod rather than `install` because those are the
# binaries the profile grants. Must stay AFTER the recursive chown above, which would otherwise
# reset the owner back to $SNAP_OWNER.
run_step "xdg-cache create" mkdir -p "$SNAP_CACHE/.xdg-cache"
run_step "xdg-cache chown" chown "$XDG_CACHE_OWNER" "$SNAP_CACHE/.xdg-cache"
run_step "xdg-cache chmod" chmod 2770 "$SNAP_CACHE/.xdg-cache"

log "Cache setup complete"
exit 0
