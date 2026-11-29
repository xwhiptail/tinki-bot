#!/usr/bin/env bash
# Runs on the bot host. Installs a release archive built from one git commit:
#   snapshot data -> stage -> test staged code -> swap -> restart -> verify,
# swapping the previous code back in if anything after the swap fails.
#
# Usage: remote-release.sh <release.tar.gz> <commit>
#
# Overrides (used by tests): TINKI_APP_ROOT, TINKI_PYTHON, TINKI_SERVICE,
# TINKI_SERVICE_USER, TINKI_SUDO (empty = run directly), TINKI_READY_TIMEOUT,
# TINKI_STABLE_SECONDS, TINKI_POLL_SECONDS, TINKI_TEST_TIMEOUT.
set -euo pipefail

ARCHIVE="${1:?release archive path required}"
COMMIT="${2:?commit required}"

APP_ROOT="${TINKI_APP_ROOT:-/opt/apps/tinki-bot}"
REPO="$APP_ROOT/repo"
DATA="$APP_ROOT/data"
BACKUP="$APP_ROOT/backup"
PYTHON="${TINKI_PYTHON:-$APP_ROOT/myenv/bin/python}"
SERVICE="${TINKI_SERVICE:-tinki-bot}"
SERVICE_USER="${TINKI_SERVICE_USER:-tinki-bot}"
SUDO="${TINKI_SUDO-sudo}"
READY_TIMEOUT="${TINKI_READY_TIMEOUT:-120}"
STABLE_SECONDS="${TINKI_STABLE_SECONDS:-10}"
POLL_SECONDS="${TINKI_POLL_SECONDS:-2}"
TEST_TIMEOUT="${TINKI_TEST_TIMEOUT:-300}"
KEEP=3

ts="$(date +%Y%m%d_%H%M%S)"
short="${COMMIT:0:7}"

log() { printf '[release] %s\n' "$*"; }
priv() { if [[ -n "$SUDO" ]]; then $SUDO "$@"; else "$@"; fi; }
as_service() { if [[ -n "$SUDO" ]]; then $SUDO -u "$SERVICE_USER" "$@"; else "$@"; fi; }
keep_newest() { # keep_newest <path>... : delete all but the newest $KEEP of the given paths
  (( $# > 0 )) || return 0
  ls -1dt "$@" | tail -n +$((KEEP + 1)) | while IFS= read -r old; do priv rm -rf -- "$old"; done
}
shopt -s nullglob

stage=""
test_data=""
cleanup() {
  [[ -n "$stage" && -d "$stage" ]] && priv rm -rf -- "$stage"
  [[ -n "$test_data" && -d "$test_data" ]] && priv rm -rf -- "$test_data"
  return 0
}
trap cleanup EXIT

mkdir -p "$BACKUP"

# 1. Snapshot runtime data. sudo: data/ holds service-only (0600) files, so
#    the snapshot is private and stays root-only.
if [[ -d "$DATA" ]]; then
  priv tar -czf "$BACKUP/data_backup_$ts.tar.gz" -C "$APP_ROOT" data
  priv chmod 600 "$BACKUP/data_backup_$ts.tar.gz"
  log "data snapshot: $BACKUP/data_backup_$ts.tar.gz"
fi
keep_newest "$BACKUP"/data_backup_*.tar.gz

# 2. Stage the release next to the live repo (same filesystem, so the swap is a rename).
stage="$(mktemp -d "$APP_ROOT/release.XXXXXX")"
tar -xzf "$ARCHIVE" -C "$stage"
printf '%s\n' "$COMMIT" > "$stage/.deploy-commit"
chmod 2775 "$stage"
find "$stage" -type d -exec chmod g+rws {} +
find "$stage" -type f -exec chmod g+rw {} +
log "staged $short in $stage"

# 3. Test the staged code as the service user, against a throwaway data dir.
test_data="$(as_service mktemp -d)"
log "running pytest on staged code"
set +e
test_output="$(cd "$stage" && as_service env TINKI_DATA_DIR="$test_data" MPLBACKEND=Agg \
  PYTHONDONTWRITEBYTECODE=1 timeout "$TEST_TIMEOUT" "$PYTHON" -m pytest -q -p no:cacheprovider 2>&1)"
test_status=$?
set -e
printf '%s\n' "$test_output" | tail -n 15
if [[ $test_status -ne 0 ]]; then
  log "FAILED: staged tests exited $test_status. Live code untouched; nothing restarted."
  exit 1
fi

# 4. Swap. The running process keeps its already-imported code until restart.
prev="$APP_ROOT/repo.prev.$ts"
priv mv "$REPO" "$prev"
priv mv "$stage" "$REPO"
stage=""
log "swapped in $short (previous code at $prev)"

wait_until_ready() { # wait_until_ready <since-epoch> -> 0 when every cog loaded and the service stays up
  local since="$1" deadline=$((SECONDS + READY_TIMEOUT)) restarts_before line loaded expected_cogs
  # Count cogs in whichever code is live now (the new release, or the restored one on rollback).
  expected_cogs="$(grep -cE "^[[:space:]]*'cogs\.[a-z_]+',?[[:space:]]*$" "$REPO/tinki-bot.py" || true)"
  restarts_before="$(priv systemctl show "$SERVICE" -p NRestarts --value)"
  while (( SECONDS < deadline )); do
    line="$(priv journalctl -u "$SERVICE" --since "@$since" --no-pager -o cat 2>/dev/null \
      | grep -o 'on_ready: cogs loaded = \[.*\]' | tail -n 1 || true)"
    if [[ -n "$line" ]]; then
      loaded="$(printf '%s' "$line" | grep -o "'[^']*'" | wc -l | tr -d ' ')"
      if [[ "$loaded" != "$expected_cogs" ]]; then
        log "on_ready reported $loaded cogs, expected $expected_cogs"
        return 1
      fi
      sleep "$STABLE_SECONDS"
      if [[ "$(priv systemctl is-active "$SERVICE" || true)" == "active" \
            && "$(priv systemctl show "$SERVICE" -p NRestarts --value)" == "$restarts_before" ]]; then
        log "Discord ready with $loaded cogs; service stable for ${STABLE_SECONDS}s"
        return 0
      fi
      log "service restarted or stopped after becoming ready"
      return 1
    fi
    sleep "$POLL_SECONDS"
  done
  log "timed out after ${READY_TIMEOUT}s waiting for on_ready"
  return 1
}

restart_and_verify() {
  local since
  since="$(date +%s)"
  priv systemctl restart "$SERVICE" || return 1
  wait_until_ready "$since"
}

# 5. Restart and verify; roll back on failure.
if ! restart_and_verify; then
  log "FAILED verification for $short; rolling back"
  priv journalctl -u "$SERVICE" -n 40 --no-pager -o cat 2>/dev/null | tail -n 40 || true
  failed="$APP_ROOT/repo.failed.$ts"
  priv mv "$REPO" "$failed"
  priv mv "$prev" "$REPO"
  if restart_and_verify; then
    log "ROLLED BACK: previous code is live again. Failed release kept at $failed"
  else
    log "ROLLBACK ALSO FAILED: check 'systemctl status $SERVICE'. Failed release at $failed"
  fi
  exit 1
fi

# 6. Keep the previous code as a root-only rollback archive.
priv tar -czf "$BACKUP/release_rollback_${ts}.tar.gz" -C "$APP_ROOT" "$(basename "$prev")"
priv chmod 600 "$BACKUP/release_rollback_${ts}.tar.gz"
priv rm -rf -- "$prev"
keep_newest "$BACKUP"/release_rollback_*.tar.gz
keep_newest "$APP_ROOT"/repo.failed.*
log "rollback archive: $BACKUP/release_rollback_${ts}.tar.gz"
log "DEPLOYED $short"
