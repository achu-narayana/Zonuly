"""The schedule: every timed job, when it runs, how long it may take — and the checks that keep them
aligned (2026-12-06, master brief P0.3 / P0.5).

The timetable is config.yaml `schedule:`, written in IST and converted to the machine's zone when the
LaunchAgents are written. One job spec:

    minutes: [5, 35]              every hour at :05 and :35
    every_hours: 2, minute: 15    every 2 h at :15 (00:15, 02:15, …)
    at: "06:00"                   daily
    at: "03:00", weekday: 0       weekly (0 = Sunday … 6 = Saturday, launchd's numbering)

plus budget_seconds, lock, enabled, and the `run.py` command it runs.

check() is the alignment report: a budget over 0.8 × the interval (most firings would find the lock
held), two jobs starting on the same minute, the API's in-process scheduler switched on next to
launchd, a LaunchAgent loaded that the schedule does not name (a paid job, say). plan() adds each
job's typical duration from scrape_run.

install(names) writes and loads LaunchAgents for the named, enabled jobs only — never "everything".

2026-12-12 (Oracle 24/7, deploy/oracle/PLAN.md, his OK): on Linux the same timetable becomes systemd units —
install_systemd() writes one zonuly-<job>.service (Type=oneshot) + .timer per enabled job (a keep_alive job
becomes a long-running service), from the same calendar() launchd uses, so config.yaml stays the only
timetable. Jobs that send mail or spend money (SYSTEMD_REFUSED) are never written. uninstall() takes every
ZoNuLy job off this machine — launchd agents unloaded and their plists moved aside (launchd reloads that
folder at login), or the systemd units stopped and removed — so two machines never run the schedule at once.
"""

from __future__ import annotations

import logging
import os
import plistlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from jobhunter import CONFIG, ROOT

log = logging.getLogger(__name__)

_S = CONFIG.get("schedule") or {}
TZ_NAME = str(_S.get("timezone", "Asia/Kolkata"))
JOBS: dict[str, dict] = dict(_S.get("jobs") or {})
MAX_BUDGET_SHARE = 0.8
PYTHON = str(ROOT / ".venv" / "bin" / "python")
LOGS = ROOT / "logs"

#: job name -> the scrape_run source that records it
RUN_SOURCE = {"tick.free": "tick:free", "tick.paid": "tick:paid", "audit": "audit", "backup": "backup",
              "poll.warm": "poll.warm", "poll.hot": "poll.hot", "poll.cold": "poll.cold"}


def interval_seconds(name: str, spec: dict | None = None) -> int | None:
    """How often a job fires, from its spec (None for an unknown job)."""
    spec = spec if spec is not None else JOBS.get(name)
    if not spec:
        return None
    if spec.get("keep_alive"):
        return None                                   # always on (launchd KeepAlive): no interval
    if spec.get("every_minutes"):
        return int(spec["every_minutes"]) * 60
    if spec.get("minutes"):
        return 3600 // max(1, len(spec["minutes"]))
    if spec.get("every_hours"):
        return int(float(spec["every_hours"]) * 3600)
    if spec.get("at"):
        return 7 * 86400 if spec.get("weekday") is not None else 86400
    return None


def _ist_offset_minutes(local_tz=None) -> int:
    """Minutes to ADD to an IST wall time to get the machine's wall time (0 on a machine in IST)."""
    from zoneinfo import ZoneInfo

    now = datetime.now(timezone.utc)
    ist = now.astimezone(ZoneInfo(TZ_NAME)).utcoffset()
    local = now.astimezone(local_tz).utcoffset() if local_tz is not None else now.astimezone().utcoffset()
    return int((local - ist).total_seconds() // 60)


def calendar(spec: dict, shift_min: int = 0) -> list[dict]:
    """launchd StartCalendarInterval entries for a spec, shifted from IST by shift_min minutes."""
    def at(h: int | None, m: int, weekday=None) -> dict:
        if h is None:                                         # hourly: only the minute moves
            return {"Minute": (m + shift_min) % 60}
        base = datetime(2026, 1, 4, h, m) + timedelta(minutes=shift_min)    # 2026-01-04 is a Sunday
        d = {"Hour": base.hour, "Minute": base.minute}
        if weekday is not None:
            d["Weekday"] = (int(weekday) + (base.date() - datetime(2026, 1, 4).date()).days) % 7
        return d

    if spec.get("keep_alive"):
        return []
    if spec.get("every_minutes"):
        # launchd has no "every N minutes" that is not a divisor of 60: spell out the day (P9.6, 45 min)
        step, first = int(spec["every_minutes"]), int(spec.get("minute", 0))
        return [at(m // 60, m % 60) for m in range(first, 1440, step)]
    if spec.get("minutes"):
        return [at(None, int(m)) for m in spec["minutes"]]
    if spec.get("every_hours"):
        step = int(spec["every_hours"])
        return [at(h, int(spec.get("minute", 0))) for h in range(int(spec.get("start_hour", 0)) % step, 24, step)]
    if spec.get("at"):
        h, m = (int(x) for x in str(spec["at"]).split(":"))
        return [at(h, m, spec.get("weekday"))]
    return []


def _start_minutes(spec: dict) -> set[int]:
    """The minutes of the day (IST) a job starts at — for the clash check."""
    out = set()
    for c in calendar(spec):
        hours = [c["Hour"]] if "Hour" in c else range(24)
        out |= {h * 60 + c["Minute"] for h in hours}
    return out


def _typical_seconds(source: str) -> float | None:
    try:
        from sqlmodel import col, select

        from jobhunter.db import ScrapeRun, get_session

        with get_session() as s:
            ds = [d for d in s.exec(select(ScrapeRun.duration_s).where(
                ScrapeRun.source == source, col(ScrapeRun.status).in_(("ok", "partial", "failed")))
                .order_by(col(ScrapeRun.started_at).desc()).limit(20)).all() if d is not None]
        return round(median(ds), 1) if ds else None
    except Exception:  # noqa: BLE001
        return None


def loaded_agents() -> dict[str, str]:
    """label -> pid ('-' when loaded and idle) for every com.zonuly LaunchAgent; on Linux, label -> the
    systemd state of each job's installed unit (the same labels, so plan() and check() read alike)."""
    if sys.platform != "darwin":
        return _systemd_loaded()
    r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    return {ln.split("\t")[-1]: ln.split("\t")[0] for ln in r.stdout.splitlines() if "com.zonuly" in ln}


def plan() -> list[dict]:
    """Every job: when, interval, budget, lock, enabled, loaded, typical duration (scrape_run)."""
    loaded = loaded_agents()
    out = []
    for name, spec in JOBS.items():
        every = interval_seconds(name, spec)
        out.append({"job": name, "label": spec.get("label"), "enabled": bool(spec.get("enabled", False)),
                    "loaded": spec.get("label") in loaded, "when_ist": _describe(spec), "interval_s": every,
                    "budget_s": spec.get("budget_seconds"), "lock": spec.get("lock"),
                    "typical_s": _typical_seconds(RUN_SOURCE.get(name, name))})
    return out


def _describe(spec: dict) -> str:
    if spec.get("keep_alive"):
        return "always on (KeepAlive)"
    if spec.get("every_minutes"):
        return f"every {spec['every_minutes']} min from :{int(spec.get('minute', 0)):02d}"
    if spec.get("minutes"):
        return "hourly at " + "/".join(f":{int(m):02d}" for m in spec["minutes"])
    if spec.get("every_hours"):
        return f"every {spec['every_hours']} h at :{int(spec.get('minute', 0)):02d}"
    if spec.get("at"):
        day = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][int(spec["weekday"])] + " " \
            if spec.get("weekday") is not None else "daily "
        return f"{day}{spec['at']}"
    return "?"


def check(*, loaded: dict | None = None) -> list[dict]:
    """The alignment problems, each {job, problem, fix}. Empty = aligned."""
    from jobhunter import tick

    problems: list[dict] = []
    for name, spec in JOBS.items():
        every, budget = interval_seconds(name, spec), spec.get("budget_seconds")
        if every and budget and budget > MAX_BUDGET_SHARE * every:
            problems.append({"job": name, "problem": f"budget {budget}s is over 0.8 × its {every}s interval",
                             "fix": "lower budget_seconds or space the runs out"})
    tf = JOBS.get("tick.free") or {}
    if tf.get("budget_seconds") and int(tf["budget_seconds"]) != tick.BUDGET_S:
        problems.append({"job": "tick.free", "problem": f"schedule budget {tf['budget_seconds']}s but the tick "
                         f"runs on tick.budget_seconds {tick.BUDGET_S}s", "fix": "make them the same"})
    seen: dict[int, str] = {}
    for name, spec in JOBS.items():
        if not spec.get("enabled"):
            continue
        for m in _start_minutes(spec):
            if m in seen and seen[m] != name:
                problems.append({"job": name, "problem": f"starts on the same minute as {seen[m]} "
                                 f"({m // 60:02d}:{m % 60:02d} IST)", "fix": "stagger the start minute"})
                break
            seen[m] = name
    problems += _lock_overlaps()
    if (CONFIG.get("api") or {}).get("scheduler", True):
        problems.append({"job": "api.scheduler", "problem": "the API's in-process scheduler is on beside launchd",
                         "fix": "api.scheduler: false — launchd is the only scheduler"})
    loaded = loaded_agents() if loaded is None else loaded
    named = {spec.get("label") for spec in JOBS.values() if spec.get("enabled")}
    keep = set(_S.get("always_loaded") or [])
    for label in loaded:
        if label not in named and label not in keep:
            problems.append({"job": label, "problem": "loaded but not an enabled job in the schedule",
                             "fix": f"launchctl unload ~/Library/LaunchAgents/{label}.plist" if sys.platform == "darwin"
                             else "run.py schedule install --systemd --all (removes units of jobs not enabled)"})
    return problems


def _windows(spec: dict) -> list[tuple[int, int]]:
    """(start, end) minutes of the week (IST) a job may hold its lock: each start + its budget."""
    budget_min = int(spec.get("budget_seconds", 0)) // 60
    out = []
    for c in calendar(spec):
        days = [c["Weekday"]] if "Weekday" in c else range(7)
        hours = [c["Hour"]] if "Hour" in c else range(24)
        for d in days:
            for h in hours:
                start = d * 1440 + h * 60 + c["Minute"]
                out.append((start, start + budget_min))
    return out


def _lock_overlaps() -> list[dict]:
    """Two enabled jobs on one lock whose windows overlap: the later firing would find it held and skip."""
    probs = []
    jobs = [(n, s) for n, s in JOBS.items() if s.get("enabled") and s.get("lock") not in (None, "none")]
    for i, (a, sa) in enumerate(jobs):
        for b, sb in jobs[i + 1:]:
            if sa["lock"] != sb["lock"]:
                continue
            wa, wb = _windows(sa), _windows(sb)
            hit = next(((x, y) for x in wa for y in wb if x[0] < y[1] and y[0] < x[1]), None)
            if hit:
                m = hit[1][0] % 1440
                probs.append({"job": b, "problem": f"shares lock {sa['lock']} with {a} and their runs overlap "
                              f"(e.g. {m // 60:02d}:{m % 60:02d} IST) — one would be skipped",
                              "fix": "move one start time, or shorten a budget"})
    return probs


def _plist(name: str, spec: dict, shift_min: int) -> dict:
    args = [PYTHON, str(ROOT / "scripts" / "run.py"), *[str(a) for a in spec["command"]]]
    if sys.platform == "darwin" and spec.get("caffeinate", True):
        # P0.3: keep the Mac from idle-sleeping while the job runs, on mains power only (-s)
        args = ["/usr/bin/caffeinate", "-i", "-s", *args]
    logfile = str(LOGS / f"{spec.get('log', name.replace('.', '-'))}.log")
    return {
        "Label": spec["label"],
        "ProgramArguments": args,
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": f"{Path.home()}/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin",
                                 "HOME": str(Path.home())},
        "StandardOutPath": logfile,
        "StandardErrorPath": logfile,
        "StartCalendarInterval": calendar(spec, shift_min),
        "RunAtLoad": False,
        "ProcessType": "Background",
        "Nice": 5,
    } if not spec.get("keep_alive") else {
        # P9.4: one long-lived process (the Bluesky Jetstream consumer). launchd restarts it when it exits —
        # after its memory guard, a crash or a reboot — at most once a ThrottleInterval.
        "Label": spec["label"],
        "ProgramArguments": [a for a in args if a not in ("/usr/bin/caffeinate", "-i", "-s")],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": f"{Path.home()}/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin",
                                 "HOME": str(Path.home())},
        "StandardOutPath": logfile,
        "StandardErrorPath": logfile,
        "KeepAlive": True,
        "RunAtLoad": True,
        "ThrottleInterval": int(spec.get("throttle_seconds", 60)),
        "ProcessType": "Background",
        "Nice": 10,
    }


def install(names: list[str], *, dry_run: bool = False, force: bool = False) -> dict:
    """Write and (re)load the LaunchAgents of the named, enabled jobs. Nothing else is touched.
    Refused while the runner lease says the VM runs the schedule (jobhunter/runner.py): one machine at a time.
    force=True is the takeover's own call, made after it has moved the lease to the Mac."""
    if sys.platform != "darwin":
        return {"error": "launchd is macOS-only — run `run.py schedule run <job>` from the host's scheduler"}
    if not dry_run and not force:
        from jobhunter import runner

        if runner.cached() == "vm":
            return {"error": "the runner lease says the Oracle VM runs the schedule — the Mac stays off. "
                             "`run.py runner status` shows why; `run.py runner takeover --yes` moves it here"}
    shift = _ist_offset_minutes()
    agents = Path.home() / "Library" / "LaunchAgents"
    out = {}
    for name in names:
        spec = JOBS.get(name)
        if not spec:
            out[name] = {"error": "no such job in schedule.jobs"}
            continue
        if not spec.get("enabled"):
            out[name] = {"skipped": "enabled: false in schedule.jobs"}
            continue
        plist = _plist(name, spec, shift)
        path = agents / f"{spec['label']}.plist"
        if dry_run:
            out[name] = {"plist": str(path), "calendar": plist.get("StartCalendarInterval", "KeepAlive"),
                         "args": plist["ProgramArguments"]}
            continue
        LOGS.mkdir(exist_ok=True)
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        path.write_bytes(plistlib.dumps(plist))
        r = subprocess.run(["launchctl", "load", str(path)], capture_output=True, text=True)
        out[name] = {"plist": str(path), "loaded": r.returncode == 0, "stderr": r.stderr.strip()[:200],
                     "calendar": plist.get("StartCalendarInterval", "KeepAlive")}
    return out


# ------------------------------------------------------------------ systemd (Linux: the Oracle VM)

#: never written as systemd units: they send mail (tick.send) or spend money (paid, Apify) or use a logged-in
#: session (social.x), or duplicate the people search the tick and the people.* jobs already run (referrals,
#: shortlist). Refused by name even when config enables them. (2026-12-12, deploy/oracle/PLAN.md §2.2)
SYSTEMD_REFUSED = {"tick.send", "tick.paid", "tick.apify", "apify", "shortlist", "referrals", "social.x",
                   "social.x_api"}
UNIT_DIR = Path("/etc/systemd/system")
UNIT_PREFIX = "zonuly-"
GENERATED = "# generated by `run.py schedule install --systemd` from config.yaml schedule: — do not edit"
ENV_FILE = "/etc/zonuly/zonuly.env"
#: every unit: no mail leaves this machine, whatever outreach.send_mode says (outreach/gmail.refuse_if_disabled)
SENDING_OFF = "ZONULY_SENDING_DISABLED=1"
#: …and a unit whose merged environment does not say exactly that does not start (the env file overrides
#: Environment=, and a garbled value there must stop the job loudly rather than switch the guard off)
SENDING_GUARD = ("ExecStartPre=/bin/sh -c 'test \"$${ZONULY_SENDING_DISABLED}\" = 1 || "
                 "{ echo \"ZONULY_SENDING_DISABLED is not 1 — refusing to start\" >&2; exit 1; }'")
#: jobs whose run pings Healthchecks itself (tick.run): no unit-level ping, or every run would ping twice
_SELF_PINGING = {"tick.free", "health.alert"}
#: a command run after the job succeeded (its failure fails the unit, so Healthchecks hears of it)
POST_HOOKS = {"backup": "deploy/oracle/backup.sh"}
#: VM-only jobs that are scripts in deploy/oracle, not run.py commands; written beside the schedule's units.
#: backup.verify (2026-12-12, Tejmul: "Should the restore check run on a schedule?"): the newest Drive copy is
#: restored to a temp file and checked every morning, in a slot no enabled job starts in.
VM_JOBS: dict[str, dict] = {
    "backup.verify": {"exec": "deploy/oracle/verify-backup.sh", "at": "06:10", "budget_seconds": 1800,
                      "log": "backup-verify"},
}
_DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
#: every scheduled unit runs only while the runner lease names the VM (2026-12-13, jobhunter/runner.py): after the
#: Mac takes over, a VM started again must not run on its old database. ExecCondition: a refusal skips, not fails.
RUNNER_GUARD_SCRIPT = "deploy/oracle/runner-guard.sh"


def unit_name(job: str) -> str:
    """zonuly-<job> with dots as dashes (tick.free -> zonuly-tick-free)."""
    return UNIT_PREFIX + job.replace(".", "-")


def on_calendar(spec: dict, shift_min: int = 0) -> list[str]:
    """systemd OnCalendar= values for a spec (the machine's local time; shift_min as for launchd)."""
    out = []
    for c in calendar(spec, shift_min):
        day = f"{_DAYS[c['Weekday']]} " if "Weekday" in c else ""
        hour = f"{c['Hour']:02d}" if "Hour" in c else "*"
        out.append(f"{day}*-*-* {hour}:{c['Minute']:02d}:00")
    return out


def _daily_or_rarer(spec: dict) -> bool:
    every = interval_seconds("", spec)
    return bool(every and every >= 86400)


def systemd_units(name: str, spec: dict, *, user: str, home: str, shift_min: int = 0) -> dict[str, str]:
    """The unit files for one job: {filename: text}."""
    unit = unit_name(name)
    log_file = LOGS / f"{spec.get('log', name.replace('.', '-'))}.log"
    cmd = (str(ROOT / spec["exec"]) if spec.get("exec") else
           " ".join([PYTHON, str(ROOT / "scripts" / "run.py"), *[str(a) for a in spec["command"]]]))
    ping = ROOT / "deploy" / "oracle" / "hc-ping.sh"
    when = _describe(spec) + ("" if spec.get("keep_alive") else " IST")
    head = [GENERATED, "[Unit]", f"Description=ZoNuLy {name} — {when}",
            "After=network-online.target", "Wants=network-online.target", ""]
    svc = ["[Service]", f"User={user}", f"Group={user}", f"WorkingDirectory={ROOT}",
           f"EnvironmentFile=-{ENV_FILE}", f"Environment=HOME={home}",
           f"Environment=PATH={home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "Environment=PYTHONUNBUFFERED=1",
           f"Environment={SENDING_OFF}",
           f"StandardOutput=append:{log_file}", f"StandardError=append:{log_file}"]
    svc.append(f"ExecCondition={ROOT / RUNNER_GUARD_SCRIPT}")
    svc.append(SENDING_GUARD)
    if spec.get("keep_alive"):
        svc += ["Type=simple", f"ExecStart={cmd}", "Restart=always",
                f"RestartSec={int(spec.get('throttle_seconds', 60))}", "MemoryMax=1G", "Nice=10", "",
                "[Install]", "WantedBy=multi-user.target", ""]
        return {f"{unit}.service": "\n".join(head + svc)}
    budget = int(spec.get("budget_seconds") or 1800)
    svc += ["Type=oneshot", f"ExecStart={cmd}", f"TimeoutStartSec={2 * budget}", "MemoryMax=3G", "Nice=5"]
    if name not in _SELF_PINGING:
        svc.insert(svc.index(f"ExecStart={cmd}"), f"ExecStartPre=-{ping} {name} start")
        svc.append(f"ExecStopPost=-{ping} {name} ${{SERVICE_RESULT}}")
    if name in POST_HOOKS:
        svc.append(f"ExecStartPost={ROOT / POST_HOOKS[name]}")
    timer = [GENERATED, "[Unit]", f"Description=ZoNuLy {name} timer — {_describe(spec)} IST", "", "[Timer]",
             *[f"OnCalendar={c}" for c in on_calendar(spec, shift_min)], "AccuracySec=30s", f"Unit={unit}.service"]
    if _daily_or_rarer(spec):
        timer.append("Persistent=true")         # a daily run missed while the box was down runs at boot
    timer += ["", "[Install]", "WantedBy=timers.target", ""]
    return {f"{unit}.service": "\n".join(head + svc + [""]), f"{unit}.timer": "\n".join(timer)}


def api_unit(*, user: str, home: str, port: int = 8000) -> dict[str, str]:
    """The API on the loopback only (reached from the Mac over an SSH tunnel); never public."""
    cmd = f"{PYTHON} {ROOT / 'scripts' / 'run.py'} serve --host 127.0.0.1 --port {port}"
    text = "\n".join([GENERATED, "[Unit]", "Description=ZoNuLy API on 127.0.0.1 (SSH tunnel only)",
                      "After=network-online.target", "", "[Service]", f"User={user}", f"Group={user}",
                      f"WorkingDirectory={ROOT}", f"EnvironmentFile=-{ENV_FILE}", f"Environment=HOME={home}",
                      f"Environment=PATH={home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "Environment=ZONULY_PUBLIC=", f"Environment={SENDING_OFF}",
                      SENDING_GUARD, f"ExecStart={cmd}", "Restart=on-failure", "RestartSec=10", "MemoryMax=2G",
                      f"StandardOutput=append:{LOGS / 'api.log'}", f"StandardError=append:{LOGS / 'api.log'}", "",
                      "[Install]", "WantedBy=multi-user.target", ""])
    return {f"{UNIT_PREFIX}api.service": text}


def systemd_jobs(names: list[str] | None) -> tuple[list[str], dict]:
    """The jobs to write (None = every enabled job) and why the others are not."""
    out: dict = {}
    want = list(JOBS) if names is None else names
    keep = []
    for n in want:
        spec = JOBS.get(n)
        if n in SYSTEMD_REFUSED:
            out[n] = {"refused": "sends mail, spends money or duplicates the people search — never on this host"}
        elif not spec:
            out[n] = {"error": "no such job in schedule.jobs"}
        elif not spec.get("enabled"):
            if names is not None:
                out[n] = {"skipped": "enabled: false in schedule.jobs"}
        else:
            keep.append(n)
    return keep, out


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", *args], capture_output=True, text=True)


def _generated_units(unit_dir: Path) -> list[Path]:
    out = []
    for p in sorted(unit_dir.glob(f"{UNIT_PREFIX}*")):
        try:
            if p.suffix in (".service", ".timer") and p.read_text().startswith(GENERATED):
                out.append(p)
        except OSError:
            continue
    return out


def install_systemd(names: list[str] | None = None, *, user: str = "zonuly", home: str = "/var/lib/zonuly",
                    unit_dir: Path = UNIT_DIR, api: bool = True, vm_jobs: bool = True, dry_run: bool = False) -> dict:
    """Write the units of the named (None = all enabled) jobs, remove generated units of jobs no longer enabled,
    reload systemd and start the timers. Linux only; root to write /etc/systemd/system."""
    if sys.platform == "darwin":
        return {"error": "systemd is Linux — on the Mac use `run.py schedule install <job>` (launchd)"}
    shift = _ist_offset_minutes()
    keep, out = systemd_jobs(names)
    files: dict[str, str] = {}
    for n in keep:
        units = systemd_units(n, JOBS[n], user=user, home=home, shift_min=shift)
        files.update(units)
        out[n] = {"units": sorted(units)}
    if api:
        files.update(api_unit(user=user, home=home))
    if vm_jobs and names is None:
        for n, spec in VM_JOBS.items():
            units = systemd_units(n, spec, user=user, home=home, shift_min=shift)
            files.update(units)
            out[n] = {"units": sorted(units)}
    if shift:
        out["warning"] = (f"this machine is {shift:+d} min from {TZ_NAME}: the timers are shifted to match, but the "
                          f"code reads the clock as IST — run `timedatectl set-timezone {TZ_NAME}`")
    if dry_run:
        return {**out, "files": files}
    if os.geteuid() != 0 and unit_dir == UNIT_DIR:
        return {"error": "writing /etc/systemd/system needs root — run with sudo"}
    LOGS.mkdir(exist_ok=True)
    unit_dir.mkdir(parents=True, exist_ok=True)
    stale = [p for p in _generated_units(unit_dir) if p.name not in files] if names is None else []
    live = unit_dir == UNIT_DIR and shutil.which("systemctl")
    for p in stale:
        if live:
            _systemctl("disable", "--now", p.name)
        p.unlink()
    for fname, text in files.items():
        (unit_dir / fname).write_text(text)
    out["removed"] = [p.name for p in stale]
    if not live:
        return out
    # systemd opens StandardOutput=append: files as root: make them first, owned by the job's account
    for n in [*keep, *(VM_JOBS if vm_jobs and names is None else ())]:
        f = LOGS / f"{({**VM_JOBS, **JOBS}[n]).get('log', n.replace('.', '-'))}.log"
        f.touch(exist_ok=True)
        try:
            shutil.chown(f, user=user, group=user)
        except (LookupError, PermissionError, OSError):
            pass
    _systemctl("daemon-reload")
    starts = [f for f in files if f.endswith(".timer")]
    starts += [f for f in files if f.endswith(".service") and f.replace(".service", ".timer") not in files]
    r = _systemctl("enable", "--now", *starts)
    out["started"] = starts if r.returncode == 0 else {"error": r.stderr.strip()[:400]}
    return out


def _systemd_loaded() -> dict[str, str]:
    """label -> 'active' / 'activating' / … for each job whose generated unit is loaded; {} without systemd."""
    if not shutil.which("systemctl"):
        return {}
    r = _systemctl("list-units", f"{UNIT_PREFIX}*", "--all", "--plain", "--no-legend")
    states = {}
    for ln in r.stdout.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            states[parts[0]] = parts[2]
    out = {}
    for name, spec in JOBS.items():
        u = unit_name(name)
        st = states.get(f"{u}.timer") or states.get(f"{u}.service")
        if st and st != "inactive":
            out[str(spec.get("label"))] = st
    return out


def uninstall(*, unit_dir: Path = UNIT_DIR) -> dict:
    """Take every ZoNuLy job off this machine (the cutover's first step and the rollback's).

    macOS: unload every loaded com.zonuly agent and move every com.zonuly plist to
    ~/Library/LaunchAgents.zonuly-off/ (unloading alone is undone at the next login — that folder holds the
    send agent). Linux: stop, disable and delete the generated units."""
    if sys.platform == "darwin":
        agents = Path.home() / "Library" / "LaunchAgents"
        off = Path.home() / "Library" / "LaunchAgents.zonuly-off"
        off.mkdir(exist_ok=True)
        out = {"unloaded": [], "moved_to": str(off), "moved": []}
        for label in sorted(loaded_agents()):
            path = agents / f"{label}.plist"
            r = subprocess.run(["launchctl", "unload", str(path)] if path.exists() else
                               ["launchctl", "remove", label], capture_output=True, text=True)
            out["unloaded"].append({label: r.returncode == 0})
        for p in sorted(agents.glob("com.zonuly.*.plist")):
            p.rename(off / p.name)
            out["moved"].append(p.name)
        out["still_loaded"] = sorted(loaded_agents())
        return out
    units = _generated_units(unit_dir)
    if units and unit_dir == UNIT_DIR and os.geteuid() != 0:
        return {"error": "needs root — run with sudo"}
    if unit_dir == UNIT_DIR and shutil.which("systemctl") and units:
        _systemctl("disable", "--now", *[p.name for p in units])
    for p in units:
        p.unlink()
    if shutil.which("systemctl") and unit_dir == UNIT_DIR:
        _systemctl("daemon-reload")
    return {"removed": [p.name for p in units],
            "still_loaded": sorted(_systemd_loaded()) if unit_dir == UNIT_DIR else []}


#: job -> "module:function" that runs it (a later phase adds its job here when it is built). The tick,
#: the audit and the backup have commands of their own.
RUNNERS: dict[str, str] = {
    "poll.hot": "jobhunter.poller:poll_hot",          # P1
    "poll.warm": "jobhunter.tick:nightly_refresh",    # P1: the feeds' full read, then the warm-tier boards
    "poll.cold": "jobhunter.poller:poll_cold",        # P1
    "today10": "jobhunter.today10:run_and_publish",   # P6; the list is then pushed to GitHub (apply_publish)
    "snapshot.publish": "jobhunter.snapshot_publish:run",  # 2026-12-08: the public instance's daily snapshot
    "visa.registers": "jobhunter.visa_registers:refresh",  # 2026-12-09: public visa-sponsor lists, weekly
    "index.discover": "jobhunter.index_discover:run",  # P2
    "feeds.fast": "jobhunter.feeds:run_fast",          # P3
    "funding.rss": "jobhunter.feeds:run_funding",      # P3
    "funding.formd": "jobhunter.feeds:run_formd",      # P3 (off until the SEC User-Agent email is set)
    "social.mastodon": "jobhunter.scrapers.social.mastodon_tags:run",    # P9.4
    "social.hn": "jobhunter.scrapers.hn_hiring:run_social",              # P9.4
    "social.classify": "jobhunter.social:classify_pending",              # P9.3
    "social.x_api": "jobhunter.scrapers.social.x_api_official:run",      # P9.4, off (checkpoint A)
    "social.x": "jobhunter.scrapers.social.x_session:run",               # 2026-12-06: the logged-in session, capped
    "people.recompute": "jobhunter.contacts.evidence:recompute_all",     # P10.5: confidence, coverage, expiry
    "people.ats": "jobhunter.contacts.engine:run_ats",                # P10.4: names on the company's own postings
    "people.github": "jobhunter.contacts.engine:run_github",          # P10.4: org members, committers, profiles
    "people.team_pages": "jobhunter.contacts.engine:run_team_pages",  # P10.4: team / about pages, then personal sites
    "people.socialbios": "jobhunter.contacts.engine:run_socialbios",  # P10.4: YC, HF, Bluesky, OpenAlex, Form D, HN
}

#: job -> scrape_run kind
RUN_KIND = {"poll.hot": "scrape", "poll.warm": "scrape", "poll.cold": "scrape", "feeds.fast": "scrape",
            "funding.rss": "discover", "funding.formd": "discover", "index.discover": "discover",
            "today10": "export", "snapshot.publish": "export", "visa.registers": "enrich", "social.mastodon": "scrape", "social.hn": "scrape", "social.x_api": "scrape", "social.x": "scrape",
            "social.classify": "enrich", "people.recompute": "enrich",
            "people.ats": "enrich", "people.github": "enrich", "people.team_pages": "enrich",
            "people.socialbios": "enrich"}


def run_job(name: str) -> dict:
    """Run one scheduled job by name (what `run.py schedule run <job>` and any non-launchd scheduler call).

    Takes the job's lock (schedule.jobs.<name>.lock); a firing that finds it held writes a `skipped`
    scrape_run row and exits — skipped never turns health red (P0.3)."""
    import fcntl
    import importlib

    from jobhunter import runs

    target = RUNNERS.get(name)
    if not target:
        return {"error": f"no runner for {name!r} yet — its phase has not been built"}
    spec = JOBS.get(name) or {}
    lock = spec.get("lock")
    lock_path = ROOT / lock if lock and lock != "none" else None
    mod, fn = target.split(":")
    with runs.track_run(name, kind=RUN_KIND.get(name, "scrape")) as rec:
        fh = None
        if lock_path:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                rec.skip(f"lock {lock} held")
                return {"skipped": f"lock {lock} held"}
        try:
            out = getattr(importlib.import_module(mod), fn)()
            rec.absorb(out)
            return out
        finally:
            if fh:
                fh.close()


__all__ = ["JOBS", "RUNNERS", "run_job", "calendar", "check", "install", "install_systemd", "interval_seconds",
           "loaded_agents", "on_calendar", "plan", "systemd_units", "uninstall"]
