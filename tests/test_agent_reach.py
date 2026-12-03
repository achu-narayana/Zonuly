"""Agent Reach beside the existing scrapers (research/reach.py, 2026-12-02): the allowlist, the
parallel merge in web.search, platform reads, the LinkedIn public-jobs source and interview reports.
No process is spawned and nothing touches the network or the database."""

from __future__ import annotations

import asyncio
import json

import pytest

from jobhunter import interviews
from jobhunter.research import backends, cache, reach, web
from jobhunter.research.models import SearchResult
from jobhunter.scrapers import REGISTRY
from jobhunter.scrapers import agent_reach as src


@pytest.fixture
def quiet(monkeypatch):
    """No cache, no channel ledger, a fresh failure state, no pacing."""
    monkeypatch.setattr(cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(cache, "put", lambda *a, **k: None)
    monkeypatch.setattr(reach.channels, "record", lambda *a, **k: None)
    monkeypatch.setattr(reach, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(reach, "_state", {})
    monkeypatch.setattr(reach, "available", lambda: True)


def _proc(payload: dict | None, ok: bool = True, err: str = "") -> backends.Proc:
    return backends.Proc(ok, out=json.dumps(payload) if payload is not None else "", err=err)


# ------------------------------------------------------------------ the allowlist


def test_login_capable_channels_are_pinned_to_public_routes():
    assert reach.argv("linkedin", "jobs", "sde Bengaluru", limit=5)[-4:-2] == ["--backend", "public-web"]
    assert "--backend" in reach.argv("reddit", "search", "x") and "public-web" in reach.argv("reddit", "read", "u")
    gh = reach.argv("github", "search", "llm")
    assert gh[gh.index("--backend") + 1] == "github-api"          # never `gh` — the user's own account
    assert "--backend" not in reach.argv("web", "search", "x")


@pytest.mark.parametrize("channel,action", [
    ("twitter", "search"), ("facebook", "search"), ("instagram", "profile"), ("boss", "search"),
    ("youtube", "transcribe"), ("xueqiu", "quote"), ("linkedin", "login"),
])
def test_everything_outside_the_policy_is_refused_before_a_process_starts(channel, action, monkeypatch):
    monkeypatch.setattr(backends, "run", lambda *a, **k: pytest.fail("a refused call must not run"))
    with pytest.raises(reach.Refused):
        reach.call(channel, action, "x")


def test_parse_skips_a_warning_line_before_the_json():
    assert reach.parse('warning: slow\n{"ok": true, "items": []}') == {"ok": True, "items": []}
    assert reach.parse("not json at all") is None


# ------------------------------------------------------------------ call(): failures and cooldowns


def test_three_failures_cool_the_channel_down(quiet, monkeypatch):
    calls = []
    monkeypatch.setattr(backends, "run", lambda *a, **k: calls.append(1) or _proc(None, ok=False, err="boom"))
    for _ in range(3):
        assert reach.call("youtube", "search", "q")["ok"] is False
    assert reach.cooling("youtube")
    assert reach.call("youtube", "search", "q")["error"].endswith("cooling down")
    assert len(calls) == 3


def test_a_rate_limit_rests_the_channel_at_once(quiet, monkeypatch):
    monkeypatch.setattr(backends, "run", lambda *a, **k: _proc(
        {"ok": False, "error": {"message": "429 Too Many Requests"}}))
    reach.call("web", "search", "q")
    assert reach.cooling("web")


def test_an_empty_answer_is_not_a_failure(quiet, monkeypatch):
    monkeypatch.setattr(backends, "run", lambda *a, **k: _proc(
        {"ok": False, "error": {"message": "Public web returned no usable content in the requested scope"}}))
    for _ in range(5):
        reach.call("reddit", "search", "q")
    assert not reach.cooling("reddit")


# ------------------------------------------------------------------ web.search runs it in parallel


def _chain_returns(monkeypatch, rows):
    monkeypatch.setattr(backends, "candidates", lambda cap: ["jina-ddg"])
    monkeypatch.setattr(web, "_jina_ddg_search", lambda q, limit, timeout: rows)


def test_search_merges_agent_reach_hits_without_duplicates(quiet, monkeypatch):
    _chain_returns(monkeypatch, [SearchResult(title="A", url="https://a.com/jobs", source="jina-ddg")])
    monkeypatch.setattr(reach, "web_search", lambda q, limit, timeout=None: [
        SearchResult(title="A again", url="https://www.a.com/jobs/", source="agent-reach"),
        SearchResult(title="B", url="https://b.io/careers", source="agent-reach")])
    out = web.search("founding engineer Bengaluru", limit=5, fresh=True)
    assert [r["url"] for r in out["results"]] == ["https://a.com/jobs", "https://b.io/careers"]
    assert out["backend"] == "jina-ddg+agent-reach"


def test_search_still_answers_when_only_agent_reach_finds_something(quiet, monkeypatch):
    _chain_returns(monkeypatch, [])
    monkeypatch.setattr(reach, "web_search", lambda q, limit, timeout=None: [
        SearchResult(title="B", url="https://b.io/careers", source="agent-reach")])
    out = web.search("q", fresh=True)
    assert out["backend"] == "agent-reach" and len(out["results"]) == 1


def test_search_with_a_domain_filter_does_not_ask_agent_reach(quiet, monkeypatch):
    monkeypatch.setattr(backends, "candidates", lambda cap: [])
    monkeypatch.setattr(reach, "web_search", lambda *a, **k: pytest.fail("filters are not Agent Reach's"))
    web.search("q", include_domains=["reddit.com"], fresh=True)


def test_search_unchanged_when_agent_reach_is_off(monkeypatch):
    monkeypatch.setattr(cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(cache, "put", lambda *a, **k: None)
    _chain_returns(monkeypatch, [SearchResult(title="A", url="https://a.com", source="jina-ddg")])
    monkeypatch.setattr(reach, "web_search", lambda *a, **k: pytest.fail("off means off"))
    assert web.search("q", fresh=True)["backend"] == "jina-ddg"


# ------------------------------------------------------------------ web.read: platform URLs


def test_a_reddit_url_is_read_through_its_channel_first(quiet, monkeypatch):
    monkeypatch.setattr(backends, "run", lambda *a, **k: _proc(
        {"ok": True, "backend": "public-web", "items": [{"title": "Razorpay SDE", "text": "Round 1: DSA"}]}))
    out = web.read("https://www.reddit.com/r/developersIndia/comments/abc123/razorpay/", fresh=True)
    assert out["backend"] == "agent-reach:reddit" and "Round 1" in out["text"]


def test_an_ordinary_url_keeps_the_old_chain(quiet, monkeypatch):
    monkeypatch.setattr(reach, "read_platform", lambda *a, **k: pytest.fail("not a platform URL"))
    monkeypatch.setattr(backends, "candidates", lambda cap: ["jina"])
    monkeypatch.setattr(web, "_read_jina", lambda url, timeout: ("Acme", "We are hiring"))
    assert web.read("https://acme.dev/careers", fresh=True)["backend"] == "jina"


# ------------------------------------------------------------------ the job source


def test_source_is_registered_and_switched_on():
    from jobhunter.pipeline import enabled_sources

    assert REGISTRY["agent_reach"] == "jobhunter.scrapers.agent_reach"
    assert "agent_reach" in enabled_sources()


def test_linkedin_hit_becomes_a_posting_named_by_its_own_title():
    raw = src.to_raw({"title": "Secfix hiring Backend Engineer Golang in India | LinkedIn",
                      "url": "https://in.linkedin.com/jobs/view/backend-engineer-golang-at-secfix-4194778910",
                      "text": "Location: 100% remote in India/Pakistan"})
    assert (raw.company_name, raw.title, raw.location) == ("Secfix", "Backend Engineer Golang", "India")
    assert raw.url == "https://www.linkedin.com/jobs/view/4194778910"
    assert raw.source == "agent-reach-linkedin"
    assert raw.remote is False          # only the description says remote: not assumed


def test_remote_comes_from_the_title_or_place_only():
    raw = src.to_raw({"title": "M0 hiring AI Engineer Intern Remote in India | LinkedIn",
                      "url": "https://in.linkedin.com/jobs/view/ai-engineer-intern-at-m0-4400000002"})
    assert raw.remote is True


@pytest.mark.parametrize("item", [
    {"title": "Backend Engineer Golang - India/Pakistan",                       # no "<Company> hiring": no name
     "url": "https://in.linkedin.com/jobs/view/backend-engineer-at-secfix-4194778910"},
    {"title": "SupplyHouse hiring Principal Backend Engineer in India | LinkedIn",   # senior
     "url": "https://in.linkedin.com/jobs/view/principal-backend-engineer-at-supplyhouse-4431509121"},
    {"title": "Acme hiring SDE in Bengaluru | LinkedIn", "url": "https://acme.com/careers/1"},  # not a job page
])
def test_hits_that_cannot_be_trusted_are_dropped(item):
    assert src.to_raw(item) is None


def test_fetch_runs_every_query_and_dedups_by_job_id(monkeypatch):
    monkeypatch.setattr(reach, "available", lambda: True)
    asked = []
    hit = {"title": "Acme hiring Software Engineer in Bengaluru, Karnataka, India | LinkedIn",
           "url": "https://in.linkedin.com/jobs/view/software-engineer-at-acme-4400000001"}
    monkeypatch.setattr(reach, "call", lambda ch, act, q, limit=None: asked.append((ch, act, q))
                        or {"ok": True, "items": [hit]})
    jobs = asyncio.run(src.fetch(None, []))
    assert len(asked) == len(src.queries()) and {a[:2] for a in asked} == {("linkedin", "jobs")}
    assert len(jobs) == 1


def test_fetch_is_empty_not_broken_without_agent_reach():
    assert asyncio.run(src.fetch(None, [])) == []


# ------------------------------------------------------------------ interviews


def test_public_reddit_hits_take_the_shape_save_reddit_reads():
    [row] = interviews.reach_reddit_items([{
        "title": "Razorpay SDE interview", "text": "OA then 2 rounds",
        "url": "https://www.reddit.com/r/leetcode/comments/1vow6f7/interview_experience_razorpay/"}])
    assert row["id"] == "1vow6f7" and row["body"] == "OA then 2 rounds" and row["comments"] == []
