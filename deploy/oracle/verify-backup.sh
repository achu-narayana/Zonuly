#!/usr/bin/env bash
# Daily (06:10 IST) proof that the off-box backup restores (2026-12-12, Tejmul: "Should the restore check run on a schedule, not
# just by hand?"). Runs as zonuly-backup-verify.service: downloads the NEWEST copy from the encrypted Drive remote,
# decrypts and decompresses it into a temp file (restore.sh), then fails unless
#   - PRAGMA integrity_check is ok (restore.sh),
#   - the copy is at most MAX_AGE_H hours old (the nightly upload is really happening), and
#   - its company / contact / job counts are at least MIN_SHARE of the live database's (not an empty or truncated file).
# The temp file is deleted either way. A failure fails the unit, and Healthchecks (ZONULY_HC_BACKUP_VERIFY) tells you.
set -euo pipefail
REMOTE="${ZONULY_BACKUP_REMOTE:-zdrive-crypt:zonuly}"
MAX_AGE_H="${ZONULY_BACKUP_MAX_AGE_H:-36}"
MIN_SHARE="${ZONULY_BACKUP_MIN_SHARE:-0.95}"
LIVE="${ZONULY_DB_PATH:?ZONULY_DB_PATH is not set}"
cd "$(dirname "$0")/../.."
work="$(mktemp -d "${TMPDIR:-/var/lib/zonuly}/verify.XXXXXX")"; trap 'rm -rf "$work"' EXIT

# no Drive remote yet: nothing off-box to verify (2026-12-13; see backup.sh). Once it exists, no backup there fails.
rclone listremotes 2>/dev/null | grep -qx "${REMOTE%%:*}:" || {
  echo "verify: Drive not set up yet (no rclone remote ${REMOTE%%:*}) — nothing off-box to verify"; exit 0; }
name="$(rclone lsf "$REMOTE" --files-only --include 'jobhunter-daily-*.db.zst' | sort | tail -1)"
[ -n "$name" ] || { echo "verify: no backups on $REMOTE"; exit 1; }
stamp="$(printf '%s' "$name" | sed -E 's/^jobhunter-daily-([0-9]{8})-([0-9]{2})([0-9]{2}).*/\1 \2:\3/')"
age_h=$(( ( $(date +%s) - $(date -d "$stamp" +%s) ) / 3600 ))
[ "$age_h" -le "$MAX_AGE_H" ] || { echo "verify: newest backup $name is ${age_h} h old (> $MAX_AGE_H)"; exit 1; }

deploy/oracle/restore.sh "$name" "$work/restored.db"
for t in company contact job; do
  got="$(sqlite3 -readonly "$work/restored.db" "SELECT count(*) FROM $t;")"
  live="$(sqlite3 -readonly "$LIVE" "SELECT count(*) FROM $t;")"
  python3 -c "import sys; g,l,m=int('$got'),int('$live'),float('$MIN_SHARE'); sys.exit(0 if l==0 or g>=m*l else 1)" \
    || { echo "verify: $t has $got rows in the backup vs $live live (< $MIN_SHARE)"; exit 1; }
  echo "verify: $t $got backed up / $live live"
done
echo "verify: $(date -Is) $name restores: integrity ok, ${age_h} h old"
