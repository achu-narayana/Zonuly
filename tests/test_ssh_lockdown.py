"""SSH lockdown on Oracle's Ubuntu image (Tejmul's review, 2026-12-12).

"The 'came in over Tailscale' check is too loose. The script accepts any address starting with 100. … It would be
safer to check the address against tailscale status." and "Ubuntu on Oracle may keep port 22 open on its own …
removing the ufw rule may not close the port."
"""
import importlib.util
import socket
from pathlib import Path

import pytest

D = Path(__file__).resolve().parent.parent / "deploy" / "oracle"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, D / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


R = _load("ssh_rules")
S = _load("scan_from_outside")

# /etc/iptables/rules.v4 as Oracle's Ubuntu image ships it (abridged; the InstanceServices chain must survive).
OCI_V4 = """*filter
:INPUT ACCEPT [0:0]
:FORWARD ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
:InstanceServices - [0:0]
-A INPUT -m state --state RELATED,ESTABLISHED -j ACCEPT
-A INPUT -p icmp -j ACCEPT
-A INPUT -i lo -j ACCEPT
-A INPUT -p udp -m udp --sport 123 -j ACCEPT
-A INPUT -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT
-A INPUT -j REJECT --reject-with icmp-host-prohibited
-A FORWARD -j REJECT --reject-with icmp-host-prohibited
-A OUTPUT -d 169.254.0.0/16 -j InstanceServices
-A InstanceServices -d 169.254.169.254/32 -p tcp -m tcp --dport 80 -j ACCEPT
COMMIT
"""


def _input(text):
    return [l for l in text.splitlines() if l.startswith("-A INPUT")]


def test_tailscale_mode_leaves_ssh_on_the_tailnet_only_before_the_reject():
    out = R.rewrite(OCI_V4, "tailscale")
    rules = _input(out)
    assert "-A INPUT -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT" not in rules
    ssh = [l for l in rules if R.is_ssh_accept(l)]
    assert ssh == ["-A INPUT -i tailscale0 -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT"]
    assert rules.index(ssh[0]) < rules.index("-A INPUT -j REJECT --reject-with icmp-host-prohibited")
    # Everything else, the instance-services rules included, is untouched.
    assert [l for l in out.splitlines() if not R.is_ssh_accept(l)] == \
           [l for l in OCI_V4.splitlines() if not R.is_ssh_accept(l)]


def test_rewrite_is_idempotent_and_open_undoes_it():
    once = R.rewrite(OCI_V4, "tailscale")
    assert R.rewrite(once, "tailscale") == once
    assert R.rewrite(once, "open") == OCI_V4


def test_allow_mode_admits_one_address_and_closes_ipv6():
    rules = _input(R.rewrite(OCI_V4, "allow", "203.0.113.7"))
    assert [l for l in rules if R.is_ssh_accept(l)] == \
           ["-A INPUT -s 203.0.113.7/32 -p tcp -m state --state NEW -m tcp --dport 22 -j ACCEPT"]
    v6 = OCI_V4.replace("icmp-host-prohibited", "icmp6-adm-prohibited")
    assert not [l for l in _input(R.rewrite(v6, "allow", "203.0.113.7", v6=True)) if R.is_ssh_accept(l)]
    with pytest.raises(ValueError):
        R.rewrite(OCI_V4, "allow", "not-an-ip")


def test_runtime_adds_the_new_rule_before_deleting_the_old_one():
    live = _input(OCI_V4) + ["-A INPUT -j ts-input"]          # tailscaled's own jump stays
    cmds = R.runtime(live, "tailscale")
    assert cmds[0] == ["-I", "INPUT", "1", "-i", "tailscale0", *R.NEW22.split()]
    assert cmds[1] == ["-D", "INPUT", *R.NEW22.split()]
    assert len(cmds) == 2
    after = [R.wanted("tailscale")] + [l for l in live if not R.is_ssh_accept(l)]
    assert R.runtime(after, "tailscale") == []                 # already done: nothing to do


@pytest.mark.parametrize("client,server,ts,ok", [
    ("100.101.102.103", "100.64.0.5", "100.64.0.5", True),     # a tailnet peer, to the VM's tailnet address
    ("100.128.0.1", "100.64.0.5", "100.64.0.5", False),        # 100.* but outside 100.64.0.0/10
    ("100.1.2.3", "100.64.0.5", "100.64.0.5", False),          # the old `100.*` check let this in
    ("100.101.102.103", "10.0.0.12", "100.64.0.5", False),     # came to the public/VCN address, not the tailnet one
    ("203.0.113.7", "100.64.0.5", "100.64.0.5", False),
    ("100.101.102.103", "100.64.0.5", "", False),              # Tailscale not up
    ("garbage", "100.64.0.5", "100.64.0.5", False),
])
def test_only_a_real_tailnet_session_may_close_the_public_port(client, server, ts, ok):
    assert R.over_tailscale(client, server, ts) is ok


def test_the_outside_scan_tells_open_from_shut():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    open_port = srv.getsockname()[1]
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    shut_port = probe.getsockname()[1]
    probe.close()                                              # nothing listens there now
    try:
        got = S.scan("127.0.0.1", [open_port, shut_port], timeout=1)
        assert got == {open_port: "OPEN", shut_port: "closed"}
        assert S.main(["127.0.0.1", "--ports", str(open_port), "--timeout", "1"]) == 1
        assert S.main(["127.0.0.1", "--ports", str(shut_port), "--timeout", "1"]) == 0
    finally:
        srv.close()


# Oracle's real rules.v6 on the Canonical Ubuntu 24.04 image (2026-12-13): policies only, no INPUT rules.
OCI_V6_EMPTY = """# CLOUD_IMG: This file was created/modified by the Cloud Image build process
# iptables configuration for Oracle Cloud Infrastructure

*filter
:INPUT ACCEPT [0:0]
:FORWARD ACCEPT [0:0]
:OUTPUT ACCEPT [0:0]
COMMIT
"""


@pytest.mark.parametrize("mode,ip", [("tailscale", None), ("allow", "203.0.113.7"), ("open", None)])
def test_a_rules_file_with_no_input_rules_is_left_as_it_is(mode, ip):
    """The first real lockdown stopped on this file; there is nothing in it to narrow."""
    assert R.rewrite(OCI_V6_EMPTY, mode, ip, v6=True) == OCI_V6_EMPTY


def test_input_rules_without_ssh_or_reject_still_stop_the_rewrite():
    odd = OCI_V6_EMPTY.replace("COMMIT", "-A INPUT -i lo -j ACCEPT\nCOMMIT")
    with pytest.raises(SystemExit):
        R.rewrite(odd, "tailscale")


def test_close_and_allow_say_how_to_keep_ssh_connection_through_sudo():
    """sudo drops SSH_CONNECTION, so `sudo lockdown-ssh.sh close` always refused (2026-12-13)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "deploy" / "oracle"
    script = (root / "lockdown-ssh.sh").read_text()
    assert script.count("--preserve-env=SSH_CONNECTION $0") == 2          # close and allow both explain it
    readme = (root / "README.md").read_text()
    assert "sudo --preserve-env=SSH_CONNECTION /opt/zonuly/deploy/oracle/lockdown-ssh.sh close" in readme
    assert "sudo /opt/zonuly/deploy/oracle/lockdown-ssh.sh close" not in readme
