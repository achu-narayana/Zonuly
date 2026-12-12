"""jobhunter/runner.py (2026-12-13): the VM runs the schedule; the Mac is the standby. One lease, one database.
Tejmul: "If it stops, then turn it on. Otherwise, if there is any chance that we have to pay … shift to Mac"."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobhunter import runner, schedule

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
GUARD = Path(__file__).resolve().parents[1] / "deploy" / "oracle" / "runner-guard.sh"


def _ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat()


def _obs(**kw) -> dict:
    base = {"lease": "vm", "vm_state": "RUNNING", "cost": 0.0, "hc": "up"}
    base.update(kw)
    return base


# ------------------------------------------------------------------ decide(): every rule

@pytest.mark.parametrize("obs,st,action", [
    (_obs(), {}, "none"),                                                        # running, pinging
    (_obs(hc=None), {}, "none"),                                                 # no key: silence not judged
    (_obs(cost=0.01), {}, "takeover"),                                           # any cost: never pay
    (_obs(cost=None), {}, "none"),                                               # cost unreadable is not a cost
    (_obs(vm_state="MISSING"), {}, "takeover"),                                  # the VM is gone
    (_obs(vm_state=None), {}, "none"),                                           # Oracle not reachable from here
    (_obs(vm_state="STOPPED"), {}, "start_vm"),                                  # first: turn it on
    (_obs(vm_state="STOPPED"), {"down_since": _ago(30), "last_start": _ago(3)}, "wait"),
    (_obs(vm_state="STOPPED"), {"down_since": _ago(30), "last_start": _ago(15)}, "start_vm"),
    (_obs(vm_state="STOPPED"), {"down_since": _ago(121), "last_start": _ago(5)}, "takeover"),
    (_obs(vm_state="STARTING"), {"down_since": _ago(10)}, "wait"),
    (_obs(vm_state="STARTING"), {"down_since": _ago(130)}, "takeover"),
    (_obs(hc="down"), {"down_since": _ago(10)}, "wait"),
    (_obs(hc="down"), {"down_since": _ago(31)}, "reboot_vm"),
    (_obs(hc="down"), {"down_since": _ago(60), "reboot_at": _ago(25)}, "wait"),
    (_obs(hc="down"), {"down_since": _ago(125), "reboot_at": _ago(90)}, "takeover"),
    (_obs(lease="mac", vm_state="STOPPED", cost=5.0), {}, "none"),               # the Mac runs: hand back by hand
    (_obs(lease=None, vm_state="STOPPED"), {}, "none"),                          # no lease: nothing decided
])
def test_decide(obs, st, action):
    assert runner.decide(obs, st, NOW)["action"] == action


def test_the_mac_never_takes_over_on_its_own_network_trouble():
    """Oracle unreachable and no Healthchecks answer: the Mac cannot tell, so it does nothing, however long."""
    for minutes in (0, 60, 600, 6000):
        d = runner.decide(_obs(vm_state=None, hc=None, cost=None), {"down_since": _ago(minutes)}, NOW)
        assert d["action"] == "none"


# ------------------------------------------------------------------ the VM's guard (ExecCondition)

def _guard(tmp_path, lease: dict | None, *, curl_ok: bool = True, cache: dict | None = None) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    served = tmp_path / "served.json"
    if lease is not None:
        served.write_text(json.dumps(lease))
    curl = bin_dir / "curl"
    # a fake curl: copies the served lease to the -o file, or fails like a network error
    curl.write_text("#!/bin/sh\n" + (
        f'out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done; '
        f'[ -f "{served}" ] && cat "{served}" > "$out" && exit 0; exit 22\n' if curl_ok else "exit 6\n"))
    curl.chmod(0o755)
    c = tmp_path / "cache.json"
    if cache is not None:
        c.write_text(json.dumps(cache))
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", ZONULY_RUNNER_LEASE_CACHE=str(c),
               ZONULY_RUNNER_LEASE_URL="https://example.invalid/runner.json")
    return subprocess.run(["sh", str(GUARD)], capture_output=True, text=True, env=env)


def test_guard_runs_while_the_lease_names_the_vm(tmp_path):
    assert _guard(tmp_path, {"active": "vm"}).returncode == 0


def test_guard_skips_when_the_lease_names_the_mac(tmp_path):
    r = _guard(tmp_path, {"active": "mac"})
    assert r.returncode == 1 and "skipping" in r.stderr


def test_guard_with_no_lease_ever_read_lets_the_primary_run(tmp_path):
    assert _guard(tmp_path, None, curl_ok=False).returncode == 0


def test_guard_remembers_the_last_lease_when_github_cannot_be_reached(tmp_path):
    """A VM started again after a takeover, with GitHub unreachable, must still not run."""
    assert _guard(tmp_path, None, curl_ok=False, cache={"active": "mac"}).returncode == 1
    assert _guard(tmp_path, {"active": "mac"}).returncode == 1
    assert json.loads((tmp_path / "cache.json").read_text())["active"] == "mac"


def test_every_scheduled_unit_carries_the_guard_and_it_comes_before_the_job():
    for name, spec in schedule.JOBS.items():
        if not spec.get("enabled") or name in schedule.SYSTEMD_REFUSED:
            continue
        svc = schedule.systemd_units(name, spec, user="zonuly", home="/var/lib/zonuly")[
            f"{schedule.unit_name(name)}.service"]
        assert f"ExecCondition={schedule.ROOT / schedule.RUNNER_GUARD_SCRIPT}" in svc
        assert svc.index("ExecCondition=") < svc.index("ExecStart=")


# ------------------------------------------------------------------ the Mac stays off while the VM runs

def test_schedule_install_refuses_while_the_lease_says_vm(monkeypatch):
    monkeypatch.setattr(schedule.sys, "platform", "darwin")
    runner.LEASE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    runner.LEASE_CACHE.write_text(json.dumps({"active": "vm"}))
    out = schedule.install(["tick.free"])
    assert "error" in out and "VM" in out["error"]
    assert schedule.install(["tick.free"], dry_run=True).get("tick.free")       # a dry run still shows the plan


def test_write_lease_publishes_to_the_data_release_and_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "_gh", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    lease = runner.write_lease("mac", "test")
    assert lease["active"] == "mac" and runner.cached() == "mac"
    args = calls[0]
    assert args[:3] == ("release", "upload", runner.LEASE_TAG) and "--clobber" in args
    assert args[args.index("-R") + 1] == runner.LEASE_REPO == "Tejmul/zonuly-data"
    with pytest.raises(ValueError):
        runner.write_lease("both", "no")


def test_a_lease_that_could_not_be_published_is_not_cached(monkeypatch):
    monkeypatch.setattr(runner, "_gh", lambda *a: subprocess.CompletedProcess(a, 1, "", "HTTP 401"))
    with pytest.raises(RuntimeError):
        runner.write_lease("mac", "test")
    assert runner.cached() is None


# ------------------------------------------------------------------ takeover order and the database swap

def test_takeover_moves_the_lease_before_it_stops_the_vm(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(runner, "write_lease", lambda a, r: seen.append(f"lease:{a}") or {"active": a})
    monkeypatch.setattr(runner, "_ssh", lambda cmd, timeout=120: seen.append(f"ssh:{cmd[:20]}")
                        or subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(runner, "_pull_live", lambda: None)
    monkeypatch.setattr(runner, "_rsync", lambda *a, **k: True)
    states = iter([{"id": "i", "state": "RUNNING"}, {"id": "i", "state": "STOPPED"}, {"id": "i", "state": "STOPPED"}])
    monkeypatch.setattr(runner, "instance", lambda: next(states))
    monkeypatch.setattr(runner, "_instance_action", lambda a, i: seen.append(f"oci:{a}") or True)
    monkeypatch.setattr(runner, "_restore_launchd", lambda: seen.append("launchd") or {})
    monkeypatch.setattr(runner, "_note", lambda *a, **k: None)
    out = runner.takeover("test")
    assert seen.index("lease:mac") < seen.index("oci:STOP") < seen.index("launchd")
    assert out["db"]["ok"] is False                     # no copy at all: the Mac keeps its own, and says so


def _db(path: Path, rows: int) -> None:
    with sqlite3.connect(path) as c:
        c.execute("create table company(id)")
        c.executemany("insert into company values (?)", [(i,) for i in range(rows)])


def test_swap_keeps_the_replaced_database_and_refuses_a_broken_copy(tmp_path):
    live, incoming = tmp_path / "jobhunter.db", tmp_path / "vm.db"
    _db(live, 1)
    _db(incoming, 5)
    subprocess.run(["zstd", "-q", str(incoming), "-o", str(incoming) + ".zst"], check=True)
    out = runner._swap_db(Path(str(incoming) + ".zst"), live)
    assert out["ok"] and Path(out["kept"]).exists()                    # moved, never deleted
    with sqlite3.connect(live) as c:
        assert c.execute("select count(*) from company").fetchone()[0] == 5
    bad = tmp_path / "bad.db.zst"
    bad.write_bytes(b"not zstd")
    assert runner._swap_db(bad, live)["ok"] is False
    with sqlite3.connect(live) as c:
        assert c.execute("select count(*) from company").fetchone()[0] == 5   # untouched


def test_handback_needs_yes_and_a_mac_lease():
    assert "error" in runner.handback()
    assert "error" in runner.handback(yes=True)          # no lease cached: nothing to hand back


def test_agents_log_to_a_file_launchd_creates(tmp_path, monkeypatch):
    """launchd exits 78 (EX_CONFIG) before the program starts when its StandardOutPath is a file another app
    created (runner.log, written from a terminal): the agents get their own log, separate from runner.log."""
    import plistlib
    import subprocess

    from jobhunter import runner

    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(runner.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, b"", b""))
    (tmp_path / "Library" / "LaunchAgents").mkdir(parents=True)
    out = runner.install_agents()
    assert set(out) == {runner.WATCH_LABEL, runner.PULL_LABEL}
    for path in out.values():
        p = plistlib.loads(open(path, "rb").read())
        assert p["StandardOutPath"] == p["StandardErrorPath"] == str(runner.AGENT_LOG)
        assert p["StandardOutPath"] != str(runner.LOG)
        assert p["ProgramArguments"][0] == "/usr/bin/caffeinate"
