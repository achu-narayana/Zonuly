"""Is ZoNuLy healthy? Decided here, by rules, from scrape_run (2026-12-06, upgrade brief WP2).

One verdict per source (every scraper, tick step, export…) and a few pipeline-wide checks; the
Today and Scrapers pages, /api/sources/health, the hourly audit and the watchdog's stale-job
alerts all read this module instead of deciding for themselves.

Per source (thresholds in config.yaml `health:`):

    red     its last 2 finished runs failed (a run left `running` for `running_stale_hours`
            counts as failed — it crashed), or it has not started a run within
            stale_factor × its schedule.
    amber   new items in the last 24 h < amber_new_share of its daily average over the 7 days
            before (when that average ≥ amber_min_avg), or more than amber_error_rate of its
            runs in the window were failed / partial (with at least amber_min_runs runs).
    green   otherwise.
    grey    no run in lookback_days (retired or switched off): listed, never alarming.

"Its schedule" (2026-12-10): `health.expected_hours.<source>` if set; else its job's interval in the launchd
timetable (config.yaml schedule.jobs); else learned — the gap_quantile gap between its bursts of starts
(runs within burst_minutes are one burst: the board rotation polls one ATS in a burst, then not for hours);
with fewer than 3 bursts, the default for its kind. A timetable job switched off is grey; a source no timetable
job runs that has been silent retired_after_days was retired (a step removed or renamed) — grey, not red.
A rolling 24 h stands in for "today", so the morning never looks like a collapse.

Pipeline checks: no new company admitted in no_new_companies_hours → red; today's CSV not written →
amber (only while `csv_daily` is on); the apply list empty → amber (n/a until the application
table exists, WP6); a stuck job or a refused database write lock (watchdog's probes) → red.

Every count comes from metrics.py. Pure functions take `now` so the tests can pin time.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from statistics import median

from sqlmodel import col, select

from jobhunter import CONFIG, metrics

log = logging.getLogger(__name__)

_H = CONFIG.get("health") or {}
RED_FAILED_RUNS = int(_H.get("red_failed_runs", 2))
STALE_FACTOR = float(_H.get("stale_factor", 2.0))
MIN_INTERVAL_H = float(_H.get("min_interval_minutes", 30)) / 60
RUNNING_STALE_H = float(_H.get("running_stale_hours", 3))
AMBER_NEW_SHARE = float(_H.get("amber_new_share", 0.40))
AMBER_MIN_AVG = float(_H.get("amber_min_avg", 5))
AMBER_ERROR_RATE = float(_H.get("amber_error_rate", 0.20))
AMBER_MIN_RUNS = int(_H.get("amber_min_runs", 3))
WINDOW_DAYS = int(_H.get("window_days", 7))
LOOKBACK_DAYS = int(_H.get("lookback_days", 14))
NO_NEW_COMPANIES_H = float(_H.get("no_new_companies_hours", 24))
CSV_DAILY = bool(_H.get("csv_daily", False))
APPLY_LIST = bool(_H.get("apply_list", True))
DEFAULT_EXPECTED_H = {"scrape": 24, "discover": 6, "enrich": 1, "score": 1, "export": 24, "tick": 0.5,
                      "audit": 1, "backup": 24, **(_H.get("default_expected_hours") or {})}
EXPECTED_H: dict = dict(_H.get("expected_hours") or {})
#: 2026-12-10: starts closer than this are one burst (tick.boards polls 30 boards of one ATS within seconds, then
#: none for hours) — the learned schedule is the gap between bursts, not between boards
BURST_MINUTES = float(_H.get("burst_minutes", 10))
#: the learned schedule is this quantile of the gaps between bursts: a rotating source's long gaps are normal
GAP_QUANTILE = float(_H.get("gap_quantile", 0.9))
#: a source that is no job in the timetable and has not run for this long was retired (its step removed or
#: renamed): grey, not red. A timetable job never retires this way — it must run while it is enabled.
RETIRED_AFTER_DAYS = float(_H.get("retired_after_days", 3))
#: sources written only when something happens (a scheduler gap): their silence is the good state, never stale
EVENT_SOURCES = frozenset(_H.get("event_sources") or ("scheduler.gap",))

ORDER = {"red": 0, "amber": 1, "green": 2, "grey": 3}


def _utcnow() -> datetime:
    from jobhunter.db import utcnow

    return utcnow()


def _hours(td: timedelta) -> float:
    return td.total_seconds() / 3600


def _fmt_h(h: float) -> str:
    return f"{h * 60:.0f} min" if h < 1 else (f"{h:.1f} h" if h < 48 else f"{h / 24:.1f} days")


# ------------------------------------------------------------------ one source

def timetable() -> dict[str, dict]:
    """scrape_run source -> {"every_h", "enabled"} for every job in config.yaml `schedule.jobs` (launchd's timetable).
    A job's own interval beats a learned one: today10 runs daily even when it was run by hand ten times yesterday."""
    from jobhunter import schedule

    out = {}
    for name, spec in schedule.JOBS.items():
        every = schedule.interval_seconds(name, spec)
        out[schedule.RUN_SOURCE.get(name, name)] = {"every_h": every / 3600 if every else None,
                                                    "enabled": bool(spec.get("enabled", True))}
    return out


def _bursts(starts: list[datetime]) -> list[datetime]:
    """Starts with every run less than BURST_MINUTES after the one before folded into one (its last start)."""
    out: list[datetime] = []
    for t in sorted(starts):
        if out and _hours(t - out[-1]) * 60 < BURST_MINUTES:
            out[-1] = t
        else:
            out.append(t)
    return out


def expected_hours(source: str, kind: str, starts: list[datetime], every_h: float | None = None) -> float:
    """How often this source runs: config override, else its timetable interval (every_h), else the GAP_QUANTILE
    gap between its bursts of starts (needs ≥ 3 bursts), else its kind's default. Never under min_interval_minutes."""
    if source in EXPECTED_H:
        return max(MIN_INTERVAL_H, float(EXPECTED_H[source]))
    if every_h:
        return max(MIN_INTERVAL_H, float(every_h))
    bursts = _bursts(starts)
    if len(bursts) >= 3:
        gaps = sorted(_hours(b - a) for a, b in zip(bursts, bursts[1:]))
        return max(MIN_INTERVAL_H, gaps[min(len(gaps) - 1, int(GAP_QUANTILE * len(gaps)))])
    return max(MIN_INTERVAL_H, float(DEFAULT_EXPECTED_H.get(kind, 24)))


def judge(source: str, kind: str, runs: list, now: datetime, job: dict | None = None) -> dict:
    """Verdict for one source from its runs (any objects with started_at, finished_at, status,
    new_items, error_sample), oldest first, and its timetable entry (timetable()[source], None when it is no
    launchd job). Pure."""
    reasons: list[str] = []
    fixes: list[str] = []
    status = "green"
    if not runs:
        return {"source": source, "kind": kind, "status": "grey", "reasons": ["no runs recorded"], "fix": None}
    last = runs[-1]
    if now - last.started_at > timedelta(days=LOOKBACK_DAYS):
        return {"source": source, "kind": kind, "status": "grey",
                "reasons": [f"no run in {LOOKBACK_DAYS} days (retired or switched off)"], "fix": None}
    if job is not None and not job["enabled"]:
        return {"source": source, "kind": kind, "status": "grey", "last_started_at": last.started_at,
                "reasons": ["switched off in the timetable (config.yaml schedule.jobs)"], "fix": None}
    if job is None and now - last.started_at > timedelta(days=RETIRED_AFTER_DAYS):
        return {"source": source, "kind": kind, "status": "grey", "last_started_at": last.started_at,
                "reasons": [f"no run for {_fmt_h(_hours(now - last.started_at))}: retired or switched off "
                            "(no timetable job runs it)"], "fix": None}

    if source in EVENT_SOURCES:
        return {"source": source, "kind": kind, "status": "grey", "last_started_at": last.started_at,
                "reasons": ["recorded only when it happens: silence is normal"], "fix": None}

    def effective(r) -> str:
        if r.status == "running" and now - r.started_at > timedelta(hours=RUNNING_STALE_H):
            return "failed"          # never finished: it crashed or was killed
        return r.status

    # red: the last N finished runs failed
    finished = [r for r in runs if effective(r) not in ("running", "skipped")]
    tail = finished[-RED_FAILED_RUNS:]
    # a source whose latest run stood down on purpose (skipped: nothing to do on this machine) is not judged on
    # the failures before it — they are history, not its state (2026-12-13: poll_replies on the VM, no Gmail)
    if (len(tail) == RED_FAILED_RUNS and effective(last) != "skipped"
            and all(effective(r) == "failed" for r in tail)):
        status = "red"
        sample = next((r.error_sample for r in reversed(tail) if r.error_sample), None)
        reasons.append(f"its last {RED_FAILED_RUNS} runs failed" + (f": {sample[:160]}" if sample else ""))
        fixes.append(f"Open its runs (/api/runs?source={source}) and the log lines tagged with the run number; "
                     "fix the cause, then let it run once.")
    # red: not run within stale_factor × schedule
    exp_h = expected_hours(source, kind, [r.started_at for r in runs], (job or {}).get("every_h"))
    silent_h = _hours(now - last.started_at)
    if silent_h > STALE_FACTOR * exp_h and effective(last) != "running":
        status = "red"
        reasons.append(f"no run for {_fmt_h(silent_h)} (it runs about every {_fmt_h(exp_h)})")
        fixes.append("Check the scheduler is running (`python scripts/run.py tick status`) and that the source is "
                     "switched on in config.yaml.")
    # amber: new items well under the usual
    window_start = now - timedelta(days=WINDOW_DAYS)
    day_ago = now - timedelta(hours=24)
    before = [r for r in runs if now - timedelta(days=WINDOW_DAYS + 1) <= r.started_at < day_ago]
    avg = sum(int(r.new_items or 0) for r in before) / WINDOW_DAYS
    today = sum(int(r.new_items or 0) for r in runs if r.started_at >= day_ago)
    if status != "red" and avg >= AMBER_MIN_AVG and today < AMBER_NEW_SHARE * avg:
        status = "amber"
        reasons.append(f"{today} new in the last 24 h against {avg:.0f} a day over the week before")
        fixes.append("The source may have changed its page or API: fetch one real response and compare it "
                     "with what the scraper expects.")
    # amber: error rate
    in_window = [r for r in runs if r.started_at >= window_start and effective(r) not in ("running", "skipped")]
    bad = sum(1 for r in in_window if effective(r) in ("failed", "partial"))
    rate = bad / len(in_window) if in_window else 0.0
    if status != "red" and len(in_window) >= AMBER_MIN_RUNS and rate > AMBER_ERROR_RATE:
        status = "amber"
        reasons.append(f"{bad} of {len(in_window)} runs in {WINDOW_DAYS} days had errors ({rate:.0%})")
        fixes.append("Read the error samples of its recent runs; a repeated one is a bug to fix, scattered "
                     "timeouts are the site being slow.")
    return {"source": source, "kind": kind, "status": status, "reasons": reasons,
            "fix": fixes[0] if fixes else None, "expected_every_h": round(exp_h, 2),
            "new_24h": today, "avg_new_per_day": round(avg, 1), "error_rate": round(rate, 3),
            "last_started_at": last.started_at, "last_status": effective(last)}


def source_health(session, now: datetime | None = None) -> list[dict]:
    """Every source that ran in the lookback window: its verdict and its 7-day numbers, worst first."""
    from jobhunter.db import ScrapeRun

    now = now or _utcnow()
    since = now - timedelta(days=LOOKBACK_DAYS + 1)
    rows = session.exec(select(ScrapeRun).where(col(ScrapeRun.started_at) >= since)
                        .order_by(ScrapeRun.started_at)).all()
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r.source, []).append(r)
    week = now - timedelta(days=WINDOW_DAYS)
    stats = metrics.run_stats(session, week)
    unique = metrics.unique_companies_by_source(session, week)
    jobs = timetable()
    out = []
    for src, rs in by.items():
        v = judge(src, rs[-1].kind, rs, now, jobs.get(src))
        st = stats.get(src) or {}
        v.update({"runs_7d": st.get("runs", 0), "errors_7d": st.get("errors", 0),
                  "new_items_7d": st.get("new_items", 0), "avg_duration_s": st.get("avg_duration_s"),
                  "unique_companies_7d": unique.get(src, 0)})
        out.append(v)
    out += policy_off()
    out.sort(key=lambda v: (ORDER[v["status"]], v["source"]))
    return out


def policy_off() -> list[dict]:
    """P10.2 (2026-12-07): the web search engines no longer asked for LinkedIn people — listed on the Scrapers
    page as "disabled by policy", grey, never alarming. Empty when research.people_search_engines is on."""
    from jobhunter.research import web

    if web.PEOPLE_ENGINES:
        return []
    return [{"source": f"people_search.{e}", "kind": "discover", "status": "grey", "policy": True,
             "reasons": ["disabled by policy (P10.2): no site:linkedin.com/in people queries to search engines"],
             "fix": None, "runs_7d": 0, "errors_7d": 0, "new_items_7d": 0, "avg_duration_s": None,
             "unique_companies_7d": 0} for e in web.POLICY_OFF_ENGINES]


# ------------------------------------------------------------------ the pipeline as a whole

def pipeline_checks(session, now: datetime | None = None, *, probes: bool = True) -> list[dict]:
    """The checks that are not one source's: new companies, today's CSV, the apply list, and the
    watchdog's live probes (a stuck job, a database that refuses a write lock)."""
    now = now or _utcnow()
    out: list[dict] = []
    n = metrics.new_companies_since(session, now - timedelta(hours=NO_NEW_COMPANIES_H))
    out.append({"key": "new_companies", "status": "green" if n else "red",
                "title": f"{n} new companies in the last {NO_NEW_COMPANIES_H:g} h",
                "fix": None if n else "Nothing new was admitted: look at the scrape and discover sources above."})
    if CSV_DAILY:
        local_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        utc_midnight = now - (datetime.now() - local_midnight)
        exp = metrics.last_export(session, utc_midnight)
        out.append({"key": "csv_today", "status": "green" if exp else "amber",
                    "title": "Today's CSV is ready" if exp else "Today's CSV has not been written",
                    "fix": None if exp else "Run the daily command, or the export on its own."})
    if APPLY_LIST:
        out.append(_apply_list_check(session))
    if probes:
        out += _watchdog_probes()
    return out


def _apply_list_check(session) -> dict:
    from sqlalchemy import inspect

    try:
        has_table = "application" in inspect(session.get_bind()).get_table_names()
    except Exception:  # noqa: BLE001
        has_table = False
    if not has_table:
        return {"key": "apply_list", "status": "grey", "title": "Apply list: not built yet (WP6)", "fix": None}
    from sqlalchemy import text

    n = int(session.execute(text("SELECT count(*) FROM application WHERE status = 'suggested'")).scalar() or 0)
    return {"key": "apply_list", "status": "green" if n else "amber", "title": f"{n} roles on the apply list",
            "fix": None if n else "The apply list is empty: check the score and liveness steps."}


def _watchdog_probes() -> list[dict]:
    """watchdog's live probes, as red items. Its stale-job check is not here: staleness is judged
    above, per source, from scrape_run."""
    try:
        from jobhunter import watchdog

        issues = watchdog.stuck_jobs() + watchdog.db_locked()
    except Exception as e:  # noqa: BLE001
        log.debug("watchdog probes failed: %s", e)
        return []
    return [{"key": i["key"], "status": "red", "title": i["title"], "fix": i.get("detail", "")[:300]} for i in issues]


def evaluate(session, now: datetime | None = None, *, probes: bool = True) -> dict:
    """Everything at once: sources, pipeline checks, the overall colour and the broken things in one
    line each (what the Today page leads with)."""
    now = now or _utcnow()
    sources = source_health(session, now)
    checks = pipeline_checks(session, now, probes=probes)
    items = [{"what": s["source"], "status": s["status"], "why": "; ".join(s["reasons"]), "fix": s["fix"]}
             for s in sources if s["status"] in ("red", "amber")]
    items += [{"what": c["key"], "status": c["status"], "why": c["title"], "fix": c["fix"]}
              for c in checks if c["status"] in ("red", "amber")]
    items.sort(key=lambda i: ORDER[i["status"]])
    overall = "red" if any(i["status"] == "red" for i in items) else ("amber" if items else "green")
    counts = {k: sum(1 for s in sources if s["status"] == k) for k in ORDER}
    return {"at": now, "overall": overall, "counts": counts, "broken": items, "sources": sources, "pipeline": checks}


__all__ = ["evaluate", "expected_hours", "judge", "pipeline_checks", "source_health"]
