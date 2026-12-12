#!/usr/bin/env python3
"""Port 22 on the VM's own firewall, the way Oracle's Ubuntu images keep it.

Oracle's Ubuntu images do not use ufw: they ship iptables rules in /etc/iptables/rules.v4 (and rules.v6), loaded at
boot by netfilter-persistent, with a rule that accepts 22/tcp from anywhere before a final REJECT. Oracle and its
community warn that enabling ufw on top of those rules conflicts with them (Tejmul's review, 2026-12-12: "Ubuntu on
Oracle may keep port 22 open on its own"). So the lockdown edits those rules, and leaves the rest of the file alone —
including the InstanceServices rules for 169.254.0.0/16 that the VM needs.

  ssh_rules.py rewrite <rules-file> tailscale | allow <ip> | open     prints the new file on stdout
  ssh_rules.py runtime tailscale | allow <ip> | open                  prints the iptables argument lists to apply live
  ssh_rules.py over-tailscale <ssh-client-ip> <ssh-server-ip> <tailscale-ip-4>   exit 0 only for a tailnet session

Standard library only: it runs with the VM's system python3, before or without the project's venv.
"""
from __future__ import annotations

import ipaddress
import sys

TAILNET = ipaddress.ip_network("100.64.0.0/10")    # Tailscale's CGNAT range: 100.64.0.0–100.127.255.255
TAILNET6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
NEW22 = "-p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT"


def is_ssh_accept(line: str) -> bool:
    """Any INPUT rule that accepts 22/tcp — the image's open-to-all one or one of ours."""
    w = line.split()
    return (len(w) > 2 and w[0] == "-A" and w[1] == "INPUT" and "--dport" in w
            and w[w.index("--dport") + 1] == "22" and w[-2:] == ["-j", "ACCEPT"])


def wanted(mode: str, ip: str | None = None, v6: bool = False) -> str | None:
    """The one rule that should accept SSH in this mode; None = SSH closed on this family."""
    if mode == "tailscale":
        return f"-A INPUT -i tailscale0 {NEW22}"
    if mode == "allow":
        addr = ipaddress.ip_address(ip or "")
        if (addr.version == 6) != v6:
            return None                                      # an IPv4 allow closes 22 on IPv6 and vice versa
        return f"-A INPUT -s {addr}/{addr.max_prefixlen} {NEW22}"
    if mode == "open":
        return f"-A INPUT {NEW22}"
    raise ValueError(f"unknown mode {mode!r}")


def rewrite(text: str, mode: str, ip: str | None = None, v6: bool = False) -> str:
    """Replace every SSH-accept rule with the one this mode wants, at the first one's place (before the REJECT)."""
    rule = wanted(mode, ip, v6)
    out, placed = [], False
    for line in text.splitlines():
        if is_ssh_accept(line):
            if rule and not placed:
                out.append(rule)
                placed = True
            continue
        if rule and not placed and line.startswith("-A INPUT") and "-j REJECT" in line:
            out.append(rule)                                  # the image had no SSH rule: put ours before REJECT
            placed = True
        out.append(line)
    if rule and not placed:
        if not any(line.startswith("-A INPUT") for line in text.splitlines()):
            # Oracle's rules.v6 has no INPUT rules at all (policy ACCEPT, and the VM has no public IPv6): there is
            # no SSH rule to narrow and no REJECT to put one before, so the file is left exactly as it is
            # (2026-12-13, the first real lockdown stopped here).
            sys.stderr.write("no INPUT rules in this file (nothing to narrow) — left unchanged\n")
            return text if text.endswith("\n") else text + "\n"
        raise SystemExit("no SSH rule and no REJECT in the INPUT chain — is this Oracle's Ubuntu image?")
    return "\n".join(out) + "\n"


def runtime(current: list[str], mode: str, ip: str | None = None, v6: bool = False) -> list[list[str]]:
    """iptables argument lists that move the live INPUT chain (from `iptables -S INPUT`) to this mode.
    The new rule goes in first, at the top, and only then is the old one deleted: the session never loses it."""
    rule = wanted(mode, ip, v6)
    cmds = []
    if rule and rule not in current:
        cmds.append(["-I", "INPUT", "1", *rule.split()[2:]])
    for line in current:
        if is_ssh_accept(line) and line != rule:
            cmds.append(["-D", *line.split()[1:]])
    return cmds


def over_tailscale(client: str, server: str, ts_ip: str) -> bool:
    """True only if this SSH session reached the VM's own tailnet address from a tailnet address."""
    try:
        c, s = ipaddress.ip_address(client), ipaddress.ip_address(server)
    except ValueError:
        return False
    return bool(ts_ip) and str(s) == ts_ip.strip() and (c in TAILNET or c in TAILNET6)


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "rewrite":
        path, mode, ip = argv[1], argv[2], (argv[3] if len(argv) > 3 else None)
        with open(path) as f:
            sys.stdout.write(rewrite(f.read(), mode, ip, v6=path.endswith("v6")))
        return 0
    if len(argv) >= 2 and argv[0] == "runtime":
        mode, ip = argv[1], (argv[2] if len(argv) > 2 else None)
        v6 = "--v6" in argv
        for cmd in runtime(sys.stdin.read().splitlines(), mode, None if ip == "--v6" else ip, v6=v6):
            print(" ".join(cmd))
        return 0
    if len(argv) == 4 and argv[0] == "over-tailscale":
        return 0 if over_tailscale(*argv[1:]) else 1
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
