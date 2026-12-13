#!/usr/bin/env bash
# Build the VM's /etc/zonuly/zonuly.env. Prints names only, never values.
#   deploy/oracle/make-vm-env.sh --github-read-token ~/zonuly-vm-gh-read.txt [--env .env] [--with-gmail] > /tmp/zonuly.env
# - Keys from the Mac's .env by ALLOWLIST only (Tejmul, 2026-12-12: no X cookies, Apify, scrape.do; Zoho unused there).
# - The scrapers' GITHUB_TOKEN is NOT copied from .env: the VM gets a token made for it, read from its own file
#   (missing file = failure), and GitHub is asked that it cannot push to Tejmul/Zonuly or Tejmul/zonuly-data.
#   Publishing uses a different token, given to `gh auth login`, never put in this file.
# - systemd's EnvironmentFile= keeps a trailing "# comment" as part of the value, so this file has no comment after a
#   value; comments sit on their own lines. ZONULY_SENDING_DISABLED must arrive as exactly "1".
set -euo pipefail
src=.env; read_token_file=""; with_gmail=0
while [ $# -gt 0 ]; do
  case "$1" in
    --env) src="$2"; shift 2 ;;
    --github-read-token) read_token_file="$2"; shift 2 ;;
    --with-gmail) with_gmail=1; shift ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
done
[ -n "$read_token_file" ] || { echo "--github-read-token <file> is required (a token made for the VM)" >&2; exit 1; }
[ -s "$read_token_file" ] || { echo "$read_token_file is missing or empty" >&2; exit 1; }
token="$(tr -d ' \r\n' < "$read_token_file")"
case "$token" in *[!A-Za-z0-9_]*|"") echo "$read_token_file does not look like a GitHub token" >&2; exit 1 ;; esac
api="${ZONULY_GITHUB_API:-https://api.github.com}"
# GitHub's repo "permissions" show the OWNER's role, not a fine-grained token's (checked 2026-12-12: a token granted
# only zonuly-data still read push=true on both repos). What does tell: GET /repos/<r>/collaborators needs the token
# to be GRANTED that repo (200) — public reads work without it. The read token must be granted neither repo.
gh_code() { curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" "$api/$1" 2>/dev/null || echo 000; }
[ "$(gh_code user)" = 200 ] || { echo "GitHub did not accept the read token (bad or expired token, or no network)" >&2; exit 1; }
for repo in Tejmul/Zonuly Tejmul/zonuly-data; do
  case "$(gh_code "repos/$repo/collaborators")" in
    403|404) echo "checked  GITHUB_TOKEN is not granted $repo (public reads only)" >&2 ;;
    200) echo "the read token is GRANTED $repo — the VM's GITHUB_TOKEN must be granted no repository" >&2; exit 1 ;;
    *) echo "could not confirm the read token's access to $repo" >&2; exit 1 ;;
  esac
done

allow=(OPENROUTER_API_KEY EXA_API_KEY INDEXNOW_KEY)
[ "$with_gmail" = 1 ] && allow+=(GMAIL_APP_PASSWORD)
echo "# /etc/zonuly/zonuly.env, made by deploy/oracle/make-vm-env.sh on $(date +%F). Mode 600, owner zonuly."
echo "# No comment may follow a value on the same line: systemd would keep it as part of the value."
echo "ZONULY_DB_PATH=/var/lib/zonuly/jobhunter.db"
echo "# no mail leaves the VM, whatever config says (outreach/gmail.refuse_if_disabled); every unit checks it is 1"
echo "ZONULY_SENDING_DISABLED=1"
echo "GITHUB_TOKEN=$token"
echo "included GITHUB_TOKEN (from $read_token_file)" >&2
for k in "${allow[@]}"; do
  line="$(grep -E "^${k}=" "$src" | tail -1 || true)"
  if [ -n "$line" ]; then printf '%s\n' "${line%%[[:space:]]#*}"; echo "included $k" >&2; else echo "missing  $k" >&2; fi
done
echo "# Healthchecks ping URLs, one per line: ZONULY_HC_TICK_FREE, ZONULY_HC_AUDIT, ZONULY_HC_BACKUP,"
echo "# ZONULY_HC_BACKUP_VERIFY, ZONULY_HC_POLL_HOT, ZONULY_HC_HEALTH_ALERT (the hourly alarm, alerts.py)"
left_out="$(grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' "$src" | tr -d = | grep -vxF -f <(printf '%s\n' "${allow[@]}") | tr '\n' ' ')"
echo "left out from $src: $left_out" >&2
