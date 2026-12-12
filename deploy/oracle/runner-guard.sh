#!/bin/sh
# ExecCondition of every scheduled ZoNuLy unit on the VM (2026-12-13, jobhunter/runner.py): run only while the
# runner lease names this machine. Exit 0 = run; exit 1 = skip cleanly (systemd marks the run skipped, not failed).
#
# The lease is runner.json on the zonuly-data release, written by the Mac (`run.py runner …`). When the Mac has
# taken over, a VM that Oracle (or anyone) starts again must not run on its old database: two machines writing two
# databases is the one thing this prevents. A lease that cannot be fetched (GitHub down, no network) falls back to
# the last one read; with none ever read, the VM is the primary and runs.
URL="${ZONULY_RUNNER_LEASE_URL:-https://github.com/Tejmul/zonuly-data/releases/download/public-data/runner.json}"
CACHE="${ZONULY_RUNNER_LEASE_CACHE:-/var/lib/zonuly/runner-lease.json}"
ME="${ZONULY_RUNNER_NAME:-vm}"

tmp="$(mktemp)"
if curl -fsSL -m 15 "$URL" -o "$tmp" 2>/dev/null && grep -q '"active"' "$tmp"; then
  cat "$tmp" > "$CACHE" 2>/dev/null || true
fi
rm -f "$tmp"

[ -s "$CACHE" ] || exit 0
active="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("active") or "")' "$CACHE" 2>/dev/null)"
if [ -n "$active" ] && [ "$active" != "$ME" ]; then
  echo "runner lease says '$active' runs the schedule, not '$ME' — skipping this run" >&2
  exit 1
fi
exit 0
