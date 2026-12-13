"""health.py — the rules that decide green / amber / red from scrape_run (2026-12-06, upgrade brief WP2).

Seeded runs, pinned time. The thresholds are config.yaml `health:`; the tests read them from the
module so a tuned threshold does not break them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine

from jobhunter import api, health, metrics, runs, watchdog
from jobhunter.db import Company, Contact, EmailCheck, Job, ScrapeRun

NOW = datetime(2026, 12, 6, 12, 0, 0)


def run(hours_ago: float, status: str = "ok", new: int = 0, error: str | None = None):
    t = NOW - timedelta(hours=hours_ago)
    return SimpleNamespace(started_at=t, finished_at=t + timedelta(minutes=1), status=status, new_items=new,
                           error_sample=error)


def daily(days: int, new: int, status: str = "ok") -> list:
    """One run a day for `days` days, oldest first, the last one 1 h ago."""
    return [run(24 * d + 1, status, new) for d in range(days - 1, -1, -1)]


# ------------------------------------------------------------------ one source

def test_a_healthy_daily_source_is_green():
    v = health.judge("greenhouse", "scrape", daily(8, new=20), NOW)
    assert v["status"] == "green" and v["reasons"] == [] and v["fix"] is None
    assert 23 <= v["expected_every_h"] <= 25            # learned from its own runs


def test_two_failed_runs_in_a_row_are_red_with_the_error():
    rs = daily(6, new=20)[:-2] + [run(25, "failed", error="run 9: HTTP 403"), run(1, "failed", error="run 10: HTTP 403")]
    v = health.judge("lever", "scrape", rs, NOW)
    assert v["status"] == "red" and "last 2 runs failed" in v["reasons"][0] and "HTTP 403" in v["reasons"][0]
    assert v["fix"]


def test_one_failure_is_not_red():
    rs = daily(6, new=20)[:-1] + [run(1, "failed")]
    assert health.judge("lever", "scrape", rs, NOW)["status"] != "red"


def test_skipped_runs_do_not_hide_two_failures_or_count_as_one():
    rs = daily(5, new=20)[:-1] + [run(30, "failed"), run(20, "skipped"), run(1, "failed")]
    assert health.judge("ashby", "scrape", rs, NOW)["status"] == "red"
    rs = daily(5, new=20) + [run(0.5, "skipped"), run(0.2, "skipped")]
    assert health.judge("ashby", "scrape", rs, NOW)["status"] == "green"


def test_a_run_left_running_for_hours_crashed():
    rs = daily(5, new=20)[:-1] + [run(30, "failed"), run(health.RUNNING_STALE_H + 1, "running")]
    v = health.judge("tick.people", "enrich", rs, NOW)
    assert v["status"] == "red" and v["last_status"] == "failed"


def test_no_run_within_twice_its_schedule_is_red():
    rs = [run(24 * d + 60) for d in range(6, -1, -1)]      # daily, the newest 60 h ago
    v = health.judge("greenhouse", "scrape", rs, NOW)
    assert v["status"] == "red" and v["reasons"][-1].startswith("no run for")


def test_a_source_in_progress_is_not_stale():
    rs = [run(24 * d + 60) for d in range(6, -1, -1)] + [run(0.5, "running")]
    assert health.judge("greenhouse", "scrape", rs, NOW)["status"] == "green"


def test_new_items_well_under_the_week_are_amber():
    rs = daily(8, new=20)[:-1] + [run(1, "ok", new=3)]       # 3 today against 20 a day
    v = health.judge("himalayas", "scrape", rs, NOW)
    assert v["status"] == "amber" and "3 new in the last 24 h" in v["reasons"][0]


def test_a_small_source_is_not_amber_for_being_small():
    rs = daily(8, new=2)[:-1] + [run(1, "ok", new=0)]        # average under amber_min_avg
    assert health.judge("yc", "scrape", rs, NOW)["status"] == "green"


def test_an_error_rate_over_the_bar_is_amber():
    rs = daily(8, new=20)
    for r in rs[-4:-1]:
        r.status = "partial"
    v = health.judge("careers", "scrape", rs, NOW)
    assert v["status"] == "amber" and "had errors" in v["reasons"][0]


def test_a_source_silent_past_the_lookback_is_grey_not_red():
    v = health.judge("cutshort", "scrape", [run(24 * (health.LOOKBACK_DAYS + 1))], NOW)
    assert v["status"] == "grey"


def test_the_schedule_is_learned_and_never_below_the_floor():
    starts = [NOW - timedelta(minutes=10 * i) for i in range(8)]   # every 10 min
    assert health.expected_hours("tick.people", "enrich", starts) == pytest.approx(health.MIN_INTERVAL_H)
    assert health.expected_hours("new", "scrape", [NOW]) == health.DEFAULT_EXPECTED_H["scrape"]


def test_a_board_polled_in_bursts_is_judged_by_the_gaps_between_bursts():
    """2026-12-10: tick.boards polls 30 boards of one ATS within seconds, then none for hours. The median gap
    between starts was ~0, so 3 quiet hours read red; the gap between bursts is the real rhythm."""
    rs = []
    for h in (40, 34, 30, 26, 20, 16, 12, 8, 4):                   # a burst of five boards every ~4–6 h
        rs += [run(h + i / 3600) for i in range(5, 0, -1)]
    v = health.judge("workable", "scrape", rs, NOW)
    assert v["status"] == "green" and v["expected_every_h"] >= 4
    assert health.judge("workable", "scrape", rs[:-5], NOW + timedelta(hours=20))["status"] == "red"


def test_a_timetable_job_is_judged_by_its_timetable():
    """today10 runs daily; ten runs by hand in one hour must not teach health it runs every few minutes."""
    rs = [run(30 + i / 6) for i in range(10, 0, -1)] + [run(21)]
    daily_job = {"every_h": 24, "enabled": True}
    v = health.judge("today10", "export", rs, NOW, daily_job)
    assert v["status"] == "green" and v["expected_every_h"] == 24
    assert health.judge("today10", "export", rs, NOW + timedelta(hours=30), daily_job)["status"] == "red"


def test_a_job_switched_off_in_the_timetable_is_grey():
    v = health.judge("social.x", "discover", daily(3, new=5)[:1], NOW + timedelta(days=3), {"every_h": 12, "enabled": False})
    assert v["status"] == "grey" and "switched off" in v["reasons"][0]


def test_a_retired_step_is_grey_but_a_silent_timetable_job_stays_red():
    rs = [run(100 + i) for i in range(10, 0, -1)]                  # every hour, then nothing for 4 days
    v = health.judge("tick.funding_rss", "enrich", rs, NOW)
    assert v["status"] == "grey" and "retired" in v["reasons"][0]
    v = health.judge("funding.rss", "enrich", rs, NOW, {"every_h": 1, "enabled": True})
    assert v["status"] == "red" and "no run for" in v["reasons"][0]


def test_the_timetable_maps_jobs_to_their_run_sources():
    t = health.timetable()
    assert t["tick:free"]["every_h"] == 0.5 and t["snapshot.publish"]["every_h"] == 24
    assert t["social.x"]["enabled"] is False


# ------------------------------------------------------------------ against a database

@pytest.fixture()
def engine(tmp_path, monkeypatch):
    eng = create_engine(f"sqlite:///{tmp_path / 'h.db'}")
    SQLModel.metadata.create_all(eng)
    runs.use_session(lambda: Session(eng))
    monkeypatch.setattr(health, "_watchdog_probes", lambda: [])   # never the live lock files / database
    monkeypatch.setattr(api, "get_session", lambda: Session(eng))
    return eng


def _seed_runs(engine, source: str, kind: str, rs: list) -> None:
    with Session(engine) as s:
        for r in rs:
            s.add(ScrapeRun(source=source, kind=kind, started_at=r.started_at, finished_at=r.finished_at,
                            status=r.status, new_items=r.new_items, error_sample=r.error_sample))
        s.commit()


def test_evaluate_puts_the_broken_first_with_what_to_do(engine):
    _seed_runs(engine, "greenhouse", "scrape", daily(8, new=20))
    _seed_runs(engine, "lever", "scrape", daily(6, new=5)[:-2] + [run(25, "failed"), run(1, "failed")])
    with Session(engine) as s:
        s.add(Company(name="Fresh Co", first_seen_at=NOW - timedelta(hours=2), first_seen_source="greenhouse"))
        s.commit()
        v = health.evaluate(s, NOW)
    assert v["overall"] == "red"
    assert v["broken"][0]["what"] == "lever" and v["broken"][0]["fix"]
    assert [x["source"] for x in v["sources"] if not x.get("policy")] == ["lever", "greenhouse"]   # worst first
    gh = v["sources"][1]
    assert gh["status"] == "green" and gh["unique_companies_7d"] == 1 and gh["runs_7d"] == 7
    assert next(c for c in v["pipeline"] if c["key"] == "new_companies")["status"] == "green"
    assert next(c for c in v["pipeline"] if c["key"] == "apply_list")["status"] == "amber"  # P6 built: list empty


def test_no_new_company_in_a_day_is_red(engine):
    with Session(engine) as s:
        s.add(Company(name="Old Co", first_seen_at=NOW - timedelta(days=3)))
        s.add(Company(name="Backfilled", first_seen_at=NOW - timedelta(hours=1), first_seen_backfilled=True))
        s.commit()
        checks = health.pipeline_checks(s, NOW)
    assert next(c for c in checks if c["key"] == "new_companies")["status"] == "red"


def test_the_csv_check_only_while_a_daily_csv_is_expected(engine, monkeypatch):
    with Session(engine) as s:
        assert not any(c["key"] == "csv_today" for c in health.pipeline_checks(s, NOW))
        monkeypatch.setattr(health, "CSV_DAILY", True)
        assert next(c for c in health.pipeline_checks(s, NOW) if c["key"] == "csv_today")["status"] == "amber"


def test_unique_companies_count_each_company_for_one_source_only(engine):
    with Session(engine) as s:
        for name, src in (("A", "greenhouse"), ("B", "greenhouse"), ("C", "hn"), ("D", "india.rss")):
            s.add(Company(name=name, first_seen_at=NOW - timedelta(days=1), first_seen_source=src))
        s.add(Company(name="Old", first_seen_at=NOW - timedelta(days=30), first_seen_source="hn"))
        s.commit()
        got = metrics.unique_companies_by_source(s, NOW - timedelta(days=7))
    assert got == {"greenhouse": 2, "hn": 1, "india.rss": 1}


# ------------------------------------------------------------------ the funnel

def test_the_funnel_is_nested_and_shows_drop_off(engine):
    with Session(engine) as s:
        s.add(EmailCheck(address="asha.dev@acme.dev", verdict="safe", source="apify"))
        s.add(Company(id=1, name="Acme", website="https://acme.dev", description="Dev tools", priority_score=70))
        s.add(Company(id=2, name="Beta", website="https://beta.dev", description="CRM", priority_score=40))
        s.add(Company(id=3, name="Gamma"))                                       # discovered only
        s.commit()
        s.add(Job(company_id=1, company_name="Acme", title="Software Engineer I", url="u1", source="ashby",
                  location="Remote - India", remote=True, description="Entry level. Work from anywhere.",
                  salary_max_lpa=60.0))
        s.add(Job(company_id=2, company_name="Beta", title="Senior Engineer", url="u2", source="lever"))
        s.add(Contact(company_id=1, name="Asha Rao", source="linkedin-public", email="asha.dev@acme.dev",
                          linkedin="https://www.linkedin.com/in/asha"))
        s.commit()
        steps = {x["key"]: x for x in metrics.funnel(s)}
    counts = [x["count"] for x in steps.values()]
    assert counts == sorted(counts, reverse=True)                              # each a subset of the last
    assert steps["discovered"]["count"] == 3 and steps["live_board"]["count"] == 2
    assert steps["eng_role"]["count"] == 2 and steps["fresher_role"]["count"] == 1
    assert steps["india_eligible"]["count"] == 1 and steps["proved_contact"]["count"] == 1
    assert steps["live_board"]["drop_pct"] == pytest.approx(33.3)
    assert steps["india_eligible"]["provisional"]


# ------------------------------------------------------------------ the API and the watchdog read it

def test_api_today_runs_and_sources_health(engine):
    _seed_runs(engine, "greenhouse", "scrape", daily(3, new=4))
    _seed_runs(engine, "export.referrals_csv", "export", [run(2)])
    runs_out = api.runs_list(source="greenhouse", since_hours=24 * 30, kind=None, limit=10)
    assert len(runs_out["runs"]) == 3 and runs_out["runs"][0]["started_at"].endswith("Z")
    sh = api.sources_health()
    gh = next(x for x in sh["sources"] if x["source"] == "greenhouse")
    assert len(gh["new_items_14d"]) == 14
    t = api.today_page()
    assert t["overall"] in ("green", "amber", "red") and "metrics" in t
    assert t["csv_latest"]["source"] == "export.referrals_csv"
    assert api.funnel_counts()["steps"][0]["key"] == "discovered"


def test_the_watchdog_stale_alert_comes_from_the_same_rule(engine, monkeypatch):
    import jobhunter.db as db

    monkeypatch.setattr(db, "get_session", lambda: Session(engine))
    monkeypatch.setattr(watchdog, "_STALE", {"free": 60})
    monkeypatch.setattr(watchdog, "JOBS", ())                 # no lock files read
    old = [run(10 + 0.5 * i) for i in range(6, -1, -1)]      # every 30 min, the newest 10 h ago
    _seed_runs(engine, "tick:free", "tick", old)
    now_local = NOW.replace(tzinfo=__import__("datetime").timezone.utc).astimezone().replace(tzinfo=None)
    issues = watchdog.stale_jobs(now_local, awake_since=now_local - timedelta(days=1))
    assert [i["key"] for i in issues] == ["stale:free"] and "no run for" in issues[0]["title"]


# ------------------------------------------------------------------ false reds the alarm must not mail (2026-12-13)

def test_a_skipped_latest_run_clears_the_failures_before_it():
    """poll_replies on the VM: two failures (no Gmail), then the fix makes it skip — it is not red any more."""
    rs = [run(3, "ok"), run(2, "failed", error="Gmail"), run(1.5, "failed", error="Gmail"), run(1, "skipped")]
    v = health.judge("tick.poll_replies", "tick", rs, NOW, {"enabled": True, "every_h": 0.5})
    assert v["status"] != "red", v["reasons"]


def test_two_failures_after_a_skip_are_still_red():
    rs = [run(3, "skipped"), run(1.5, "failed", error="x"), run(1, "failed", error="x")]
    assert health.judge("lever", "scrape", rs, NOW)["status"] == "red"


def test_an_event_source_is_never_stale():
    """scheduler.gap is written only when the scheduler missed time: its silence is the good state."""
    rs = [run(24 * 4), run(24 * 2), run(20)]
    v = health.judge("scheduler.gap", "tick", rs, NOW)
    assert v["status"] == "grey" and "silence is normal" in v["reasons"][0]
