"""Suite-wide isolation."""

from __future__ import annotations

from dataclasses import replace

import pytest

from jobhunter.outreach import inboxes
from jobhunter.research import reach


@pytest.fixture(autouse=True)
def _no_agent_reach(monkeypatch):
    """No test spawns the real `agent-reach` CLI (2026-12-02: it runs beside web.search, web.read,
    the scraper registry and interviews once installed). A test that wants it patches it back."""
    monkeypatch.setattr(reach, "available", lambda: False)


@pytest.fixture(autouse=True)
def _gmail_only_inbox_pool(monkeypatch):
    """No test sees the sending inboxes configured on this machine (2026-10-30: once movin@'s
    password was in .env, the send tests started sending through it). The pool is the Gmail
    alone; a test that wants more inboxes sets them itself (test_inboxes.py)."""
    # the Gmail as the older tests know it: it may take a guessed address (the live config
    # may say gmail_verified_only)
    gmail_box = replace(inboxes._gmail(), verified_only=False)
    monkeypatch.setattr(inboxes, "all_inboxes", lambda: [gmail_box])
    monkeypatch.setattr(inboxes, "ready", lambda: [gmail_box])


@pytest.fixture(autouse=True)
def _no_run_recording_into_the_live_db():
    """No test records a scrape_run into the live database (2026-12-06, WP2): runs.track_run writes
    only through a session factory a test supplies (runs.use_session); without one, under pytest,
    it records nothing. Reset after every test so one test's factory never leaks into the next."""
    from jobhunter import runs

    runs.use_session(None)
    yield
    runs.use_session(None)


@pytest.fixture(autouse=True)
def _no_live_visa_registers(monkeypatch, tmp_path_factory):
    """No test reads the sponsor lists downloaded on this machine (2026-12-09, data/visa_registers/): a company
    called "London" in a test matched a real London firm. A test that wants lists writes its own."""
    from jobhunter import visa_registers

    monkeypatch.setattr(visa_registers, "DIR", tmp_path_factory.mktemp("visa_registers"))
    visa_registers._index.cache_clear()


@pytest.fixture(autouse=True)
def _no_send_ledger_in_the_live_db(monkeypatch, tmp_path_factory):
    """No test reads or writes the live send ledger (2026-12-12): ledger.status() INSERTS today's row when there
    is none, and it opened db.DB_PATH directly — so any test reaching an API page that shows the quota wrote a
    sendledger row into the live jobhunter.db, and on a fresh checkout (no jobhunter.db) it failed with "no such
    table: sendledger". Each test gets an empty ledger of its own; a test that wants one sets ledger.DB_PATH."""
    from sqlmodel import SQLModel, create_engine

    from jobhunter.db import SendLedger
    from jobhunter.outreach import ledger

    path = tmp_path_factory.mktemp("ledger") / "ledger.db"
    eng = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(eng, tables=[SendLedger.__table__])
    eng.dispose()
    monkeypatch.setattr(ledger, "DB_PATH", path)


@pytest.fixture(autouse=True)
def _no_research_cache_in_the_live_db(monkeypatch, tmp_path_factory):
    """No test reads or writes the live research cache (2026-12-12): tests/test_p10_engines_off.py stored a fake
    search result ("Airbyte engineering blog" -> https://a.dev) in the live jobhunter.db, where a real lookup could
    have been served it for 24 h. Each test gets an empty cache file of its own."""
    from jobhunter.research import cache

    monkeypatch.setattr(cache, "DB_PATH", tmp_path_factory.mktemp("research_cache") / "cache.db")
    monkeypatch.setattr(cache, "_READY", False)


@pytest.fixture(autouse=True)
def _no_model_ledger_in_the_live_db(monkeypatch, tmp_path_factory):
    """No test reads or writes the live model-call ledger (llm_call, 2026-12-12): its counts gate the day's free
    requests and now which models are skipped as withdrawn. Each test gets an empty ledger of its own."""
    from jobhunter import openrouter

    monkeypatch.setattr(openrouter, "DB_PATH", tmp_path_factory.mktemp("llm_ledger") / "llm.db")
    monkeypatch.setattr(openrouter, "_READY", False)


@pytest.fixture(autouse=True)
def _no_live_public_instance(monkeypatch):
    """No test asks the live public instance anything (2026-12-12: fresh_publish.since() reads its /api/health,
    PLAN.md §10). A test that wants it sets fresh_publish.PUBLIC_API and fakes the HTTP call."""
    from jobhunter import fresh_publish

    monkeypatch.setattr(fresh_publish, "PUBLIC_API", "")


@pytest.fixture(autouse=True)
def _no_live_runner_lease(monkeypatch, tmp_path):
    """No test reads or writes the real runner lease, state or standby copies (2026-12-13, jobhunter/runner.py):
    the lease decides which machine runs the schedule, and schedule.install refuses while it says "vm"."""
    from jobhunter import runner

    base = tmp_path / "runner"
    monkeypatch.setattr(runner, "LEASE_CACHE", base / "runner-lease.json")
    monkeypatch.setattr(runner, "STATE", base / "runner-state.json")
    monkeypatch.setattr(runner, "STANDBY", base / "standby")
    monkeypatch.setattr(runner, "NIGHTLY", base / "standby" / "jobhunter-vm-latest.db.zst")
    monkeypatch.setattr(runner, "LOCK", base / "runner.lock")
    monkeypatch.setattr(runner, "LOG", base / "runner.log")
    monkeypatch.setattr(runner, "HC_KEY_FILE", base / "no-hc-key.txt")


@pytest.fixture(autouse=True)
def _no_live_resume_store(tmp_path_factory):
    """No test reads or writes the resumes in data/accounts.db (2026-12-17, #104): a signed-in user's page now looks
    up their stored resume. Each test gets an empty store of its own; a test that wants one sets it."""
    from jobhunter.accounts import resumes

    resumes.set_store(resumes.SqliteResumes(tmp_path_factory.mktemp("resumes") / "accounts.db"))
    resumes._running.clear()
    yield
    resumes.set_store(None)
