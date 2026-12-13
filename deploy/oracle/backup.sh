#!/usr/bin/env bash
# Off-box copy of the nightly backup (2026-12-12, deploy/oracle/PLAN.md §2.8, Tejmul: "Yes to 7 days of encrypted
# backups in Google Drive"). Runs as ExecStartPost of zonuly-backup.service, after `run.py backup` has made and
# verified data/backups/jobhunter-daily-*.db.zst. Uploads it to the rclone crypt remote (encrypted on this machine;
# Drive only ever holds ciphertext), checks the size, then deletes remote copies older than ZONULY_BACKUP_KEEP_DAYS.
# A failure fails the unit, so Healthchecks reports it.
set -euo pipefail
REMOTE="${ZONULY_BACKUP_REMOTE:-zdrive-crypt:zonuly}"
KEEP_DAYS="${ZONULY_BACKUP_KEEP_DAYS:-7}"
cd "$(dirname "$0")/../.."

command -v rclone >/dev/null || { echo "backup.sh: rclone is not installed"; exit 1; }
# Drive not connected yet (2026-12-13: it mailed DOWN for a setup step he already knew about): the local copy is
# made and checked by run.py backup; say so and stop here. Once the remote exists, every failure below fails the unit.
rclone listremotes | grep -qx "${REMOTE%%:*}:" || {
  echo "backup.sh: Drive not set up yet (no rclone remote ${REMOTE%%:*}) — local copy only; run deploy/oracle/setup-backup-remote.sh"; exit 0; }

latest="$(ls -1t data/backups/jobhunter-daily-*.db.zst 2>/dev/null | head -1 || true)"
[ -n "$latest" ] || { echo "backup.sh: no data/backups/jobhunter-daily-*.db.zst to upload"; exit 1; }
name="$(basename "$latest")"
size="$(stat -c %s "$latest")"

rclone copyto "$latest" "$REMOTE/$name" --retries 3 --low-level-retries 10
remote_size="$(rclone lsjson "$REMOTE/$name" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["Size"])')"
[ "$remote_size" = "$size" ] || { echo "backup.sh: uploaded size $remote_size != local $size"; exit 1; }

# only after a good upload, and only this job's own files
rclone delete "$REMOTE" --min-age "${KEEP_DAYS}d" --include "jobhunter-daily-*.db.zst"
echo "backup.sh: $(date -Is) uploaded $name ($((size / 1048576)) MB compressed) to $REMOTE; kept:"
rclone lsl "$REMOTE" --include "jobhunter-daily-*.db.zst"
