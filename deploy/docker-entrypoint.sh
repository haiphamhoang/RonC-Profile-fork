#!/bin/sh
set -eu

PYTHON_BIN="${RONC_PROFILE_PYTHON:-/app/.venv/bin/python}"
PROFILE_ROOT="${FOXPROFILE_DATA_DIR:-/data/camoufox_data}"
SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
CLEAN_LOCKS="$SCRIPT_DIR/clean-profile-locks.sh"

log() {
    printf '[entrypoint] %s\n' "$*"
}

if ! mkdir -p "$PROFILE_ROOT"; then
    log "ERROR: cannot create profile data directory $PROFILE_ROOT"
    exit 1
fi
if ! PROFILE_ROOT=$(cd "$PROFILE_ROOT" && pwd -P); then
    log "ERROR: cannot access profile data directory $PROFILE_ROOT"
    exit 1
fi
OWNER_LOCK="$PROFILE_ROOT/.ronc-profile-owner.lock"

if [ ! -w "$PROFILE_ROOT" ]; then
    log "ERROR: $PROFILE_ROOT is not writable by uid $(id -u); fix volume ownership or the image user"
    exit 1
fi

# Hold exclusive ownership of the profile data root for this container's whole
# lifetime (fd 9 is inherited by the app after exec below). A second container
# using the same profile volume must not clean locks or start browsers.
if ! command -v flock >/dev/null 2>&1; then
    log "ERROR: flock is required to protect the profile data root; refusing to start"
    exit 1
fi
if [ -L "$OWNER_LOCK" ] || { [ -e "$OWNER_LOCK" ] && [ ! -f "$OWNER_LOCK" ]; }; then
    log "ERROR: unsafe profile ownership lock path: $OWNER_LOCK"
    exit 1
fi
exec 9>>"$OWNER_LOCK"
if ! flock -n 9; then
    log "ERROR: profile data root $PROFILE_ROOT is held by another running container (or its filesystem does not support flock); refusing to start"
    exit 1
fi

if [ ! -x "$CLEAN_LOCKS" ]; then
    log "ERROR: profile-lock cleanup helper is missing at $CLEAN_LOCKS"
    exit 1
fi

# Only now, as the exclusive owner and before the app starts, remove locks left
# behind by a previous container whose hostname/PID no longer exist.
log "acquired profile data ownership: $PROFILE_ROOT"
"$CLEAN_LOCKS" "$PROFILE_ROOT"

# A named volume mounted at /data starts with the browser cache baked into the
# image; a bind mount starts empty. Fetch the pinned default browser only when
# it is not installed yet, so normal restarts do not touch the network here.
# RONC_PROFILE_PYTHON is an internal override for exercising this entrypoint
# without network access; the image uses the venv interpreter by default.
if ! "$PYTHON_BIN" -c "from camoucat.pkgman import installed_verstr; installed_verstr()" >/dev/null 2>&1; then
    echo "Camoucat browser not found in /data; downloading the pinned build..." >&2
    "$PYTHON_BIN" -m camoucat fetch
fi

# exec keeps the app as Tini's direct child and keeps the ownership lock open.
exec "$@"
