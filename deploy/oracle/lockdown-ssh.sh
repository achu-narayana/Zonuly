#!/usr/bin/env bash
# Take SSH off the public internet (2026-12-12, Tejmul: "does the runbook limit port 22 to your IP (or use Tailscale
# or a bastion)?"). Run as root on the VM, in this order:
#   lockdown-ssh.sh tailscale     join your tailnet (free Personal plan; prints a login URL the first time)
#   lockdown-ssh.sh close         ONLY from an SSH session that came in over Tailscale: the VM's firewall then accepts
#                                 22 on tailscale0 only. Refuses otherwise, so it cannot lock you out. sudo drops
#                                 SSH_CONNECTION, so run it as: sudo --preserve-env=SSH_CONNECTION lockdown-ssh.sh close
#   lockdown-ssh.sh allow <ip>    the alternative without Tailscale: port 22 only from one address (yours)
#   lockdown-ssh.sh open          undo (from the Oracle serial console, README §2a, if ever needed)
# Then, REQUIRED in every mode: remove (Tailscale) or narrow to <ip>/32 (allow) the VCN security list's 22/tcp rule,
# and check from outside: python3 deploy/oracle/scan_from_outside.py <public ip>   (README §2a).
#
# The VM's firewall is Oracle's own iptables rules (/etc/iptables/rules.v4 + rules.v6, loaded at boot by
# netfilter-persistent), which accept 22 from anywhere. Oracle warns against ufw on these images, so this edits
# those rules — live and in the files — through ssh_rules.py, and leaves every other rule as it is.
# Keys only, no root login (01-zonuly-ssh.conf) and fail2ban's sshd jail stay on in every mode.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
RULES="python3 $HERE/ssh_rules.py"

apply() {   # apply <mode> [ip]: the files first (what boot loads), then the live chains (new rule in, then old out)
  local mode="$1" ip="${2:-}" fam file cmd flag stamp
  [ -f /etc/iptables/rules.v4 ] || { echo "/etc/iptables/rules.v4 is missing — not Oracle's Ubuntu image? stopping"; exit 1; }
  stamp="$(date +%Y%m%d-%H%M%S)"
  for fam in v4 v6; do
    file=/etc/iptables/rules.$fam; cmd=iptables; flag=""
    [ "$fam" = v6 ] && { cmd=ip6tables; flag=--v6; }
    if [ -f "$file" ]; then
      cp -p "$file" "$file.zonuly-$stamp"                     # kept: the way back is `open` or this copy
      $RULES rewrite "$file" "$mode" $ip > "$file.zonuly-new"
      install -m 644 -o root -g root "$file.zonuly-new" "$file"
      rm -f "$file.zonuly-new"
    fi
    command -v "$cmd" >/dev/null || continue
    "$cmd" -S INPUT | $RULES runtime "$mode" $ip $flag | while read -r args; do
      # shellcheck disable=SC2086   # args is an iptables argument list, split on purpose
      "$cmd" $args
    done
  done
  if command -v ufw >/dev/null && ufw status | grep -q 'Status: active'; then
    echo "WARNING: ufw is active on top of Oracle's iptables rules — Oracle advises against it. 'ufw disable' it."
  fi
  echo "INPUT now accepts 22/tcp via:"; iptables -S INPUT | grep -- '--dport 22 ' || echo "  (nothing — SSH closed on IPv4)"
}

case "${1:-}" in
  tailscale)
    command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
    tailscale up --ssh=false --hostname zonuly-vm
    echo "tailnet address: $(tailscale ip -4)"
    echo "Now, from the Mac (Tailscale app signed in to the same account): ssh -o HostName=$(tailscale ip -4) zonuly"
    ;;
  close)
    ts_ip="$(tailscale ip -4 2>/dev/null | head -1 || true)"
    [ -n "$ts_ip" ] || { echo "Tailscale is not up — run: $0 tailscale"; exit 1; }
    [ -n "${SSH_CONNECTION:-}" ] || { echo "SSH_CONNECTION is empty (sudo drops it) — run: sudo --preserve-env=SSH_CONNECTION $0 close"; exit 1; }
    read -r client _ server _ <<< "${SSH_CONNECTION:-}"
    # The session must have reached the VM's own tailnet address from a tailnet address (100.64.0.0/10) …
    $RULES over-tailscale "${client:-}" "${server:-}" "$ts_ip" || {
      echo "this session is ${client:-?} -> ${server:-?}, not over Tailscale to $ts_ip — reconnect via $ts_ip, then run close"
      exit 1; }
    # … and that address must be a peer tailscaled knows (tailscale status), not just a number in the range.
    tailscale whois "$client" >/dev/null 2>&1 || { echo "$client is not a peer in this tailnet (tailscale whois) — refusing"; exit 1; }
    apply tailscale
    echo "Done on the VM. REQUIRED next: delete the 22/tcp ingress rule from the VCN security list, then scan (README §2a)."
    ;;
  allow)
    ip="${2:?the address to allow, e.g. 203.0.113.7}"
    [ -n "${SSH_CONNECTION:-}" ] || { echo "SSH_CONNECTION is empty (sudo drops it) — run: sudo --preserve-env=SSH_CONNECTION $0 allow $ip"; exit 1; }
    read -r client _ <<< "${SSH_CONNECTION:-}"
    [ "${client:-}" = "$ip" ] || { echo "this session comes from ${client:-?}, not $ip — allowing $ip would cut you off"; exit 1; }
    apply allow "$ip"
    echo "Done on the VM. REQUIRED next: set the VCN security list's 22/tcp source to $ip/32, then scan from another"
    echo "network (README §2a). If your ISP changes your address you will need the serial console — Tailscale avoids that."
    ;;
  open)
    apply open
    ;;
  *) sed -n '2,15p' "$0"; exit 1 ;;
esac
