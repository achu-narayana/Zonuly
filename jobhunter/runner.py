"""Which machine runs the schedule: the Oracle VM (primary) or the Mac (standby). 2026-12-13.

Tejmul, on cutover day: "First, the VMs run 24/7 … If it stops, then turn it on. Otherwise, if there is any chance
that we have to pay for a VM, then shift to Mac again", and "In one place, we should have the data". He never
upgrades to Pay As You Go, so the fallback is the Mac, never a paid plan.

ONE LEASE decides who runs: `runner.json` on the zonuly-data release, `{"active": "vm" | "mac", ...}`.
  - On the VM every scheduled unit runs deploy/oracle/runner-guard.sh as its ExecCondition: a lease that names
    another machine skips the job, so a VM that Oracle (or anyone) starts again later cannot run on its old
    database while the Mac runs. ONE database at a time: it moves with the lease.
  - On the Mac `schedule.install` refuses while the cached lease says "vm" (force=True is the takeover's).

The Mac's watchdog (`run.py runner watch`, launchd every 15 min, label in.tejmul.zonuly-runner.watch, so the
schedule's own com.zonuly.* install / uninstall never touch it) asks Oracle and Healthchecks, never just its own
network: a Mac that cannot reach the VM is not a reason to take over.
  1. Any cost this month above 0 (Oracle's usage API)           -> take over at once, and stop the VM.
  2. The instance is gone (TERMINATED / not found)               -> take over.
  3. STOPPED (Oracle's idle reclaim, a crash)                    -> start it again (free); still down after
                                                                    takeover_after_minutes -> take over.
  4. RUNNING but Healthchecks says tick.free is down             -> soft reboot after reboot_after_minutes;
                                                                    still silent after takeover_after_minutes ->
                                                                    take over. Without a Healthchecks read key
                                                                    this rule is off (the Mac alone cannot tell).
Takeover: lease -> mac, stop the VM's units, pull its database (or use the nightly copy), stop the VM through
Oracle's API (the fence), swap the Mac's database, load the Mac's jobs. Handback is by hand (`runner handback`),
after his OK: the database moves again, the lease goes back to "vm".

Nothing here deletes a database: a replaced one is moved to data/standby/ with a timestamp.
"""

from __future__ import annotations

import configparser
import fcntl
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobhunter import CONFIG, ROOT

log = logging.getLogger(__name__)

_R = CONFIG.get("runner") or {}
_L = _R.get("lease") or {}
LEASE_REPO = _L.get("repo", "Tejmul/zonuly-data")
LEASE_TAG = _L.get("tag", "public-data")
LEASE_ASSET = _L.get("asset", "runner.json")
LEASE_URL = f"https://github.com/{LEASE_REPO}/releases/download/{LEASE_TAG}/{LEASE_ASSET}"
#: the Mac's copy of the last lease it read or wrote (schedule.install reads only this, never the network)
LEASE_CACHE = ROOT / "data" / "runner-lease.json"
STATE = ROOT / "data" / "runner-state.json"
STANDBY = ROOT / "data" / "standby"
NIGHTLY = STANDBY / "jobhunter-vm-latest.db.zst"
LOCK = ROOT / "data" / "runner.lock"
LOG = ROOT / "logs" / "runner.log"
# the agents' stdout/stderr: a file launchd creates itself. launchd refuses (exit 78, EX_CONFIG, before the program
# starts) to open a log another app created, as runner.log was, made from a terminal (2026-12-13)
AGENT_LOG = ROOT / "logs" / "runner-agent.log"

VM_NAME = (_R.get("vm") or {}).get("name", "zonuly")
SSH_HOST = (_R.get("vm") or {}).get("ssh_host", "zonuly")
VM_DB = (_R.get("vm") or {}).get("db_path", "/var/lib/zonuly/jobhunter.db")
VM_CODE = (_R.get("vm") or {}).get("code", "/opt/zonuly")
RESTART_GAP_MIN = int(_R.get("restart_gap_minutes", 10))
REBOOT_AFTER_MIN = int(_R.get("reboot_after_minutes", 30))
TAKEOVER_AFTER_MIN = int(_R.get("takeover_after_minutes", 120))
HC_CHECK = _R.get("healthchecks_check", "tick.free")
HC_KEY_FILE = Path(os.path.expanduser(_R.get("healthchecks_key_file", "~/zonuly-hc-api.txt")))
OCI = shutil.which("oci") or os.path.expanduser("~/.local/bin/oci")
WATCH_LABEL = "in.tejmul.zonuly-runner.watch"
PULL_LABEL = "in.tejmul.zonuly-runner.pull"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="seconds") if t else None


def _parse(s: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat(s) if s else None
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t and t.tzinfo is None else t


def _note(msg: str, *, notify: bool = False) -> None:
    """One line in logs/runner.log (and the log), and on the Mac's screen when it matters."""
    log.info("runner: %s", msg)
    try:
        LOG.parent.mkdir(exist_ok=True)
        with LOG.open("a") as f:
            f.write(f"{utcnow().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass
    if notify and shutil.which("osascript"):
        subprocess.run(["osascript", "-e", f'display notification {json.dumps(msg[:200])} with title "ZoNuLy runner"'],
                       capture_output=True)


# ------------------------------------------------------------------ the lease

def cached() -> str | None:
    """'vm' | 'mac' from the Mac's cached lease, or None when there is none (read-only, no network)."""
    try:
        return json.loads(LEASE_CACHE.read_text()).get("active")
    except (OSError, ValueError, AttributeError):
        return None


def _http_get(url: str, timeout: float = 15.0) -> str | None:
    import httpx

    try:
        r = httpx.get(url, timeout=timeout, follow_redirects=True)
    except Exception:  # noqa: BLE001 — unreachable is an answer here
        return None
    return r.text if r.status_code == 200 else None


def read_lease() -> dict | None:
    """The published lease ({'active': ...}), refreshing the Mac's cache; None when it cannot be read."""
    text = _http_get(LEASE_URL)
    try:
        lease = json.loads(text) if text else None
    except ValueError:
        lease = None
    if isinstance(lease, dict) and lease.get("active") in ("vm", "mac"):
        LEASE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        LEASE_CACHE.write_text(json.dumps(lease, indent=1))
        return lease
    return None


def _gh(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}   # the Mac's own login
    return subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=120)


def write_lease(active: str, reason: str) -> dict:
    """Publish {'active': active} to the zonuly-data release (the Mac's gh login), and cache it."""
    if active not in ("vm", "mac"):
        raise ValueError(f"lease must name vm or mac, not {active!r}")
    lease = {"active": active, "since": _iso(utcnow()), "reason": reason, "by": os.uname().nodename}
    LEASE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LEASE_CACHE.with_name(LEASE_ASSET)
    tmp.write_text(json.dumps(lease, indent=1))
    r = _gh("release", "upload", LEASE_TAG, str(tmp), "-R", LEASE_REPO, "--clobber")
    if r.returncode != 0:
        raise RuntimeError(f"could not publish the lease: {r.stderr.strip()[:300]}")
    LEASE_CACHE.write_text(json.dumps(lease, indent=1))
    if tmp != LEASE_CACHE:
        tmp.unlink(missing_ok=True)
    _note(f"lease -> {active} ({reason})", notify=True)
    return lease


# ------------------------------------------------------------------ what Oracle and Healthchecks say

def _oci(*args: str, timeout: int = 120) -> dict | list | None:
    """Run the OCI CLI; parsed JSON, {} for no output, None when the call failed."""
    env = dict(os.environ, SUPPRESS_LABEL_WARNING="True", PYTHONWARNINGS="ignore")
    try:
        r = subprocess.run([OCI, *args], capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        log.info("oci %s failed: %s", " ".join(args[:3]), r.stderr.strip()[:200])
        return None
    try:
        return json.loads(r.stdout) if r.stdout.strip() else {}
    except ValueError:
        return None


def tenancy() -> str | None:
    """The tenancy OCID from ~/.oci/config (never stored in this public repo)."""
    cp = configparser.ConfigParser()
    cp.read(os.path.expanduser("~/.oci/config"))
    return cp.get("DEFAULT", "tenancy", fallback=None)


def instance() -> dict | None:
    """{'id', 'state'} of the VM named VM_NAME; {'state': 'MISSING'} when Oracle lists none; None if Oracle
    cannot be asked (no network, the CLI failed) — never read as 'gone'."""
    t = tenancy()
    if not t:
        return None
    data = _oci("compute", "instance", "list", "--compartment-id", t, "--all", "--display-name", VM_NAME)
    if data is None:
        return None
    rows = [r for r in (data.get("data") if isinstance(data, dict) else []) or []
            if r.get("lifecycle-state") != "TERMINATED"]
    if not rows:
        return {"id": None, "state": "MISSING"}
    return {"id": rows[0]["id"], "state": rows[0]["lifecycle-state"]}


def month_cost() -> float | None:
    """Oracle's computed cost for this month (usage API), or None when it cannot be read. Any amount above 0
    is a non-free resource (or trial credit being spent): the one thing he never wants."""
    t = tenancy()
    if not t:
        return None
    now = utcnow()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=32)).replace(day=1)
    data = _oci("usage-api", "usage-summary", "request-summarized-usages", "--tenant-id", t,
                "--granularity", "MONTHLY", "--query-type", "COST",
                "--time-usage-started", start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "--time-usage-ended", end.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if data is None:
        return None
    items = ((data.get("data") or {}).get("items") if isinstance(data, dict) else None) or []
    return round(sum(float(i.get("computed-amount") or 0) for i in items), 4)


def healthchecks() -> dict | None:
    """{'status': up|down|grace|new|paused, 'last_ping': iso} of HC_CHECK from the Healthchecks API with a
    READ-ONLY key (~/zonuly-hc-api.txt), or None without a key or an answer. Healthchecks hears the VM from the
    VM's own network, so 'down' there is not this Mac's network trouble."""
    try:
        key = HC_KEY_FILE.read_text().strip()
    except OSError:
        return None
    if not key:
        return None
    import httpx

    try:
        r = httpx.get("https://healthchecks.io/api/v3/checks/", headers={"X-Api-Key": key}, timeout=20)
        checks = r.json().get("checks", []) if r.status_code == 200 else []
    except Exception:  # noqa: BLE001
        return None
    for c in checks:
        if c.get("name") == HC_CHECK:
            return {"status": c.get("status"), "last_ping": c.get("last_ping")}
    return None


def observe() -> dict:
    lease = read_lease()
    inst = instance()
    return {"lease": (lease or {}).get("active") or cached(), "lease_read": lease is not None,
            "vm_state": inst["state"] if inst else None, "vm_id": inst.get("id") if inst else None,
            "cost": month_cost(), "hc": (healthchecks() or {}).get("status")}


# ------------------------------------------------------------------ the decision (pure: every rule tested)

def decide(obs: dict, st: dict, now: datetime) -> dict:
    """{'action': none | wait | start_vm | reboot_vm | takeover, 'reason': ...} from what was observed and the
    watchdog's own memory (st: down_since, last_start, reboot_at)."""
    if obs.get("lease") == "mac":
        return {"action": "none", "reason": "the Mac runs (lease mac) — handback is by hand"}
    if obs.get("lease") != "vm":
        return {"action": "none", "reason": "no lease read yet — nothing is decided without one"}
    cost = obs.get("cost")
    if cost is not None and cost > 0:
        return {"action": "takeover", "reason": f"Oracle reports a cost this month ({cost}) — never pay"}
    state = obs.get("vm_state")
    if state is None:
        return {"action": "none", "reason": "Oracle could not be asked (this Mac's network?) — no action"}
    if state == "MISSING":
        return {"action": "takeover", "reason": "the VM is gone (Oracle lists no instance)"}
    down_since = _parse(st.get("down_since"))
    down_for = (now - down_since).total_seconds() / 60 if down_since else 0.0
    if state == "RUNNING":
        if obs.get("hc") != "down":
            return {"action": "none", "reason": "running" + ("" if obs.get("hc") else " (no Healthchecks key: "
                                                             "silence is not checked)")}
        if down_for >= TAKEOVER_AFTER_MIN:
            return {"action": "takeover", "reason": f"running but silent for {down_for:.0f} min after a reboot"}
        if down_for >= REBOOT_AFTER_MIN and not st.get("reboot_at"):
            return {"action": "reboot_vm", "reason": f"running but silent for {down_for:.0f} min"}
        return {"action": "wait", "reason": f"running but silent for {down_for:.0f} min"}
    if state == "STOPPED":
        if down_for >= TAKEOVER_AFTER_MIN:
            return {"action": "takeover", "reason": f"stopped for {down_for:.0f} min and would not start"}
        last = _parse(st.get("last_start"))
        if last and (now - last).total_seconds() / 60 < RESTART_GAP_MIN:
            return {"action": "wait", "reason": "a start was asked for a few minutes ago"}
        return {"action": "start_vm", "reason": "Oracle reports the VM stopped"}
    # STARTING, STOPPING, PROVISIONING, MOVING …
    if down_for >= TAKEOVER_AFTER_MIN:
        return {"action": "takeover", "reason": f"{state} for {down_for:.0f} min"}
    return {"action": "wait", "reason": f"the VM is {state}"}


def _healthy(obs: dict) -> bool:
    return obs.get("vm_state") == "RUNNING" and obs.get("hc") != "down"


def _load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=1))


# ------------------------------------------------------------------ actions

def _instance_action(action: str, vm_id: str | None) -> bool:
    if not vm_id:
        return False
    return _oci("compute", "instance", "action", "--instance-id", vm_id, "--action", action) is not None


def _ssh(cmd: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=15",
                           SSH_HOST, cmd], capture_output=True, text=True, timeout=timeout)


#: data/ travels with the database (the sent registers, CSVs, published files); never these
DATA_EXCLUDES = ["--exclude=backups", "--exclude=cache", "--exclude=standby", "--exclude=*.lock",
                 "--exclude=cutover.db*", "--exclude=runner-*.json"]


def _rsync(src: str, dst: str, tries: int = 8, extra: list[str] | None = None) -> bool:
    """Resumable copy over SSH (Tailscale drops on a slow line, 2026-12-13): --partial, retried."""
    for _ in range(tries):
        r = subprocess.run(["rsync", "-a", "--partial", "--inplace", "--timeout=60", *(extra or []), "-e",
                            "ssh -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=4", src, dst],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return True
        time.sleep(10)
    return False


def pull_nightly() -> dict:
    """Copy the VM's newest nightly backup (data/backups/jobhunter-daily-*.db.zst, made at 00:30) to
    data/standby/jobhunter-vm-latest.db.zst — one file, replaced only by a complete copy. It is what a takeover
    starts from when the VM cannot be reached, and a copy of the data outside Oracle."""
    r = _ssh(f"ls -1t {VM_CODE}/data/backups/jobhunter-daily-*.db.zst 2>/dev/null | head -1")
    remote = r.stdout.strip() if r.returncode == 0 else ""
    if not remote:
        return {"pulled": False, "why": "the VM could not be reached or has no nightly backup yet"}
    STANDBY.mkdir(parents=True, exist_ok=True)
    part = NIGHTLY.with_suffix(".zst.part")
    if not _rsync(f"{SSH_HOST}:{remote}", str(part)):
        return {"pulled": False, "why": "the copy kept failing"}
    if subprocess.run(["zstd", "-t", "-q", str(part)], capture_output=True).returncode != 0:
        return {"pulled": False, "why": "the copy is not a valid zstd file"}
    part.replace(NIGHTLY)
    meta = {"from": remote, "at": _iso(utcnow()), "bytes": NIGHTLY.stat().st_size}
    NIGHTLY.with_suffix(".json").write_text(json.dumps(meta, indent=1))
    _note(f"nightly copy pulled: {Path(remote).name} ({meta['bytes'] // 1048576} MB)")
    return {"pulled": True, **meta}


def _pull_live() -> Path | None:
    """With the VM reachable and its units stopped: an online copy of its database, compressed, copied here."""
    r = _ssh(f"sudo -u zonuly sqlite3 {VM_DB} \".backup /tmp/zonuly-takeover.db\" && "
             "zstd -q -f -T0 /tmp/zonuly-takeover.db -o /tmp/zonuly-takeover.db.zst && rm -f /tmp/zonuly-takeover.db",
             timeout=1800)
    if r.returncode != 0:
        return None
    STANDBY.mkdir(parents=True, exist_ok=True)
    dst = STANDBY / f"jobhunter-vm-takeover-{utcnow():%Y%m%d-%H%M}.db.zst"
    return dst if _rsync(f"{SSH_HOST}:/tmp/zonuly-takeover.db.zst", str(dst)) else None


def _swap_db(src_zst: Path, db: Path) -> dict:
    """Put src_zst in place as db. The database it replaces is MOVED to data/standby/ (never deleted); an
    integrity failure puts it back."""
    STANDBY.mkdir(parents=True, exist_ok=True)
    stamp = f"{utcnow():%Y%m%d-%H%M%S}"
    kept = STANDBY / f"mac-replaced-{stamp}.db"
    new = db.with_name(db.name + ".incoming")
    if subprocess.run(["zstd", "-d", "-q", "-f", str(src_zst), "-o", str(new)], capture_output=True).returncode:
        return {"ok": False, "why": f"could not unpack {src_zst.name}"}
    with sqlite3.connect(new) as c:
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    if not ok:
        new.unlink(missing_ok=True)
        return {"ok": False, "why": "the copy failed its integrity check"}
    if db.exists():
        db.replace(kept)
        for side in ("-wal", "-shm"):
            p = db.with_name(db.name + side)
            if p.exists():
                p.replace(kept.with_name(kept.name + side))
    new.replace(db)
    return {"ok": True, "kept": str(kept)}


def _restore_launchd() -> dict:
    """The Mac's jobs back on: every enabled schedule job, plus the always-loaded agents parked by uninstall."""
    from jobhunter import schedule

    off = Path.home() / "Library" / "LaunchAgents.zonuly-off"
    agents = Path.home() / "Library" / "LaunchAgents"
    for label in schedule._S.get("always_loaded") or []:
        p = off / f"{label}.plist"
        if p.exists():
            p.replace(agents / p.name)
            subprocess.run(["launchctl", "load", str(agents / p.name)], capture_output=True)
    names = [n for n, s in schedule.JOBS.items() if s.get("enabled")]
    return schedule.install(names, force=True)


def takeover(reason: str, *, dry_run: bool = False) -> dict:
    """The Mac takes the schedule. In this order, so two machines never write two databases:
    1. lease -> mac (a VM job that starts from now on skips itself);
    2. if the VM answers: stop its units and copy its database live;
    3. stop the VM through Oracle's API (the fence: it holds even when this Mac cannot reach the VM);
    4. the newest copy (live > nightly) replaces the Mac's database — the old one is moved, not deleted;
    5. the Mac's jobs are loaded."""
    steps = ["lease -> mac", "stop the VM's units + copy its database (if it answers)", "stop the VM (Oracle API)",
             "swap the Mac's database for the newest copy", "load the Mac's jobs"]
    if dry_run:
        return {"would": steps, "reason": reason}
    from jobhunter.db import DB_PATH

    out: dict = {"reason": reason}
    out["lease"] = write_lease("mac", reason)
    live = None
    if _ssh("true", timeout=40).returncode == 0:
        _ssh("sudo systemctl stop 'zonuly-*.timer' 'zonuly-*.service'", timeout=600)
        live = _pull_live()
        out["data_dir"] = _rsync(f"{SSH_HOST}:{VM_CODE}/data/", f"{ROOT / 'data'}/", extra=DATA_EXCLUDES)
    out["live_copy"] = str(live) if live else None
    inst = instance() or {}
    if inst.get("state") not in (None, "MISSING", "STOPPED") and _instance_action("STOP", inst.get("id")):
        for _ in range(60):
            if (instance() or {}).get("state") == "STOPPED":
                break
            time.sleep(10)
    out["vm_state"] = (instance() or {}).get("state")
    src = live or (NIGHTLY if NIGHTLY.exists() else None)
    if src is None:
        out["db"] = {"ok": False, "why": "no copy of the VM's database here — the Mac keeps its own (older) one"}
    else:
        out["db"] = _swap_db(src, DB_PATH)
    out["jobs"] = _restore_launchd()
    _note(f"TAKEOVER: the Mac runs the schedule ({reason}); database from "
          f"{(live or src or 'the Mac itself')}", notify=True)
    return out


def handback(*, yes: bool = False) -> dict:
    """The VM takes the schedule back (by hand, after his OK — the database moves): the Mac's jobs off and idle,
    a fresh copy, the VM started, the copy put in place there, then lease -> vm."""
    if not yes:
        return {"error": "handback moves the database to the VM — run with --yes once he has said so"}
    if cached() != "mac":
        return {"error": "the lease does not say the Mac runs — nothing to hand back"}
    from jobhunter import schedule
    from jobhunter.db import DB_PATH

    out: dict = {"uninstall": schedule.uninstall()}
    STANDBY.mkdir(parents=True, exist_ok=True)
    copy = STANDBY / "handback.db"
    copy.unlink(missing_ok=True)
    with sqlite3.connect(DB_PATH) as src, sqlite3.connect(copy) as dst:
        src.backup(dst)
    with sqlite3.connect(copy) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return {**out, "error": "the Mac's copy failed its integrity check — the Mac's jobs are off; fix first"}
        counts = c.execute("SELECT (SELECT count(*) FROM company),(SELECT count(*) FROM contact),"
                           "(SELECT count(*) FROM job)").fetchone()
    subprocess.run(["zstd", "-q", "-f", "-T0", str(copy), "-o", str(copy) + ".zst"], check=True)
    inst = instance() or {}
    if inst.get("state") == "STOPPED":
        _instance_action("START", inst.get("id"))
    for _ in range(90):
        if _ssh("true", timeout=30).returncode == 0:
            break
        time.sleep(20)
    else:
        return {**out, "error": "the VM did not answer over SSH — the Mac's jobs are off, the lease still says mac"}
    if not _rsync(str(copy) + ".zst", f"{SSH_HOST}:/tmp/zonuly-handback.db.zst"):
        return {**out, "error": "copy to the VM failed — the lease still says mac"}
    stamp = f"{utcnow():%Y%m%d-%H%M%S}"
    put = _ssh("set -e; sudo systemctl stop 'zonuly-*.timer' 'zonuly-*.service'; "
               f"sudo -u zonuly mv {VM_DB} {VM_DB}.before-handback-{stamp} 2>/dev/null || true; "
               f"sudo -u zonuly zstd -d -q -f /tmp/zonuly-handback.db.zst -o {VM_DB}; rm -f /tmp/zonuly-handback.db.zst; "
               f"sudo -u zonuly sqlite3 {VM_DB} 'PRAGMA integrity_check' && sudo -u zonuly sqlite3 {VM_DB} "
               "\"SELECT (SELECT count(*) FROM company)||','||(SELECT count(*) FROM contact)||','||"
               "(SELECT count(*) FROM job)\"", timeout=1800)
    got = put.stdout.split()
    if put.returncode != 0 or not got or got[0] != "ok" or got[-1] != ",".join(map(str, counts)):
        return {**out, "error": f"the VM's copy does not match ({put.stdout.strip()[-120:]}) — lease still mac"}
    if not _rsync(f"{ROOT / 'data'}/", f"{SSH_HOST}:/tmp/zonuly-data/", extra=DATA_EXCLUDES):
        return {**out, "error": "data/ did not reach the VM — the lease still says mac"}
    _ssh(f"sudo rsync -a /tmp/zonuly-data/ {VM_CODE}/data/ && sudo chown -R zonuly:zonuly {VM_CODE}/data "
         "&& rm -rf /tmp/zonuly-data", timeout=600)
    out["lease"] = write_lease("vm", "handback")
    _ssh(f"sudo {VM_CODE}/.venv/bin/python {VM_CODE}/scripts/run.py schedule install --systemd --all", timeout=600)
    _note("HANDBACK: the VM runs the schedule again", notify=True)
    return {**out, "counts": counts}


def watch() -> dict:
    """One watchdog pass (launchd, every 15 min). Never two at once."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"skipped": "another watchdog pass is running"}
        now = utcnow()
        obs = observe()
        st = _load_state()
        if obs.get("lease") == "vm" and obs.get("vm_state") is not None:
            if _healthy(obs):
                st.pop("down_since", None)
                st.pop("reboot_at", None)
            else:
                st.setdefault("down_since", _iso(now))
        d = decide(obs, st, now)
        act = d["action"]
        if act == "start_vm":
            ok = _instance_action("START", obs.get("vm_id"))
            st["last_start"] = _iso(now)
            _note(f"VM stopped — start asked ({'ok' if ok else 'Oracle refused'})", notify=True)
        elif act == "reboot_vm":
            ok = _instance_action("SOFTRESET", obs.get("vm_id"))
            st["reboot_at"] = _iso(now)
            _note(f"VM silent — soft reboot asked ({'ok' if ok else 'Oracle refused'})", notify=True)
        elif act == "takeover":
            d["takeover"] = takeover(d["reason"])
            st.clear()
        st["last_watch"] = {"at": _iso(now), **{k: obs.get(k) for k in ("lease", "vm_state", "cost", "hc")},
                            "action": act, "reason": d["reason"]}
        _save_state(st)
        return {"observed": obs, **d}


def status() -> dict:
    nightly = None
    try:
        nightly = json.loads(NIGHTLY.with_suffix(".json").read_text())
    except (OSError, ValueError):
        pass
    return {"observed": observe(), "state": _load_state(), "nightly_copy": nightly,
            "healthchecks_key": HC_KEY_FILE.exists()}


# ------------------------------------------------------------------ the Mac's two agents

def install_agents(*, dry_run: bool = False) -> dict:
    """The watchdog (every watch_minutes) and the nightly pull (pull_at, Mac local time) as LaunchAgents with
    their own label prefix, so `schedule install/uninstall` and `schedule check` never touch them."""
    import plistlib
    import sys

    if sys.platform != "darwin":
        return {"error": "the standby watchdog runs on the Mac"}
    from jobhunter.schedule import PYTHON

    agents = Path.home() / "Library" / "LaunchAgents"
    logs = ROOT / "logs"
    env = {"PATH": f"{Path.home()}/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", "HOME": str(Path.home())}
    hh, mm = (int(x) for x in str(_R.get("pull_at", "01:30")).split(":"))
    # started through caffeinate, as every schedule job is (schedule._plist): a pass keeps the Mac awake while it runs
    run = ["/usr/bin/caffeinate", "-i", "-s", PYTHON, str(ROOT / "scripts" / "run.py"), "runner"]
    plists = {
        WATCH_LABEL: {"Label": WATCH_LABEL, "ProgramArguments": [*run, "watch"],
                      "StartInterval": int(_R.get("watch_minutes", 15)) * 60, "RunAtLoad": True},
        PULL_LABEL: {"Label": PULL_LABEL, "ProgramArguments": [*run, "pull"],
                     "StartCalendarInterval": {"Hour": hh, "Minute": mm}, "RunAtLoad": False},
    }
    out = {}
    for label, p in plists.items():
        p.update({"WorkingDirectory": str(ROOT), "EnvironmentVariables": env, "ProcessType": "Background",
                  "StandardOutPath": str(AGENT_LOG), "StandardErrorPath": str(AGENT_LOG)})
        path = agents / f"{label}.plist"
        out[label] = str(path)
        if dry_run:
            continue
        logs.mkdir(exist_ok=True)
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        path.write_bytes(plistlib.dumps(p))
        subprocess.run(["launchctl", "load", str(path)], capture_output=True)
    return out


__all__ = ["cached", "read_lease", "write_lease", "decide", "watch", "takeover", "handback", "pull_nightly",
           "status", "install_agents"]
