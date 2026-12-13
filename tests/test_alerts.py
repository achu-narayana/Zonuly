"""alerts.py — the hourly alarm: anything red -> a Healthchecks fail ping with the reasons (2026-12-13)."""

from __future__ import annotations

from jobhunter import alerts, heartbeat, schedule


def _verdict(*items):
    return {"overall": "red" if any(i["status"] == "red" for i in items) else "green", "broken": list(items)}


def test_nothing_red_is_no_alert():
    v = _verdict({"what": "greenhouse", "status": "amber", "why": "slow day", "fix": None})
    assert alerts.message(v, [], "vm") is None


def test_red_sources_and_failed_units_are_listed_with_their_fix():
    v = _verdict({"what": "lever", "status": "red", "why": "its last 2 runs failed: HTTP 403", "fix": "open its runs"},
                 {"what": "gem", "status": "amber", "why": "slow", "fix": None})
    text = alerts.message(v, ["zonuly-people-github.service"], "zonuly")
    assert "2 problem(s)" in text and "lever: its last 2 runs failed: HTTP 403" in text and "fix: open its runs" in text
    assert "zonuly-people-github.service" in text and "gem" not in text      # amber is never mailed


def test_run_pings_fail_with_the_reasons_and_success_when_clear(monkeypatch):
    import contextlib

    from jobhunter import db, health

    monkeypatch.setattr(db, "init_db", lambda *a, **k: None)          # never the live database
    monkeypatch.setattr(db, "get_session", lambda *a, **k: contextlib.nullcontext(None))
    sent = []
    monkeypatch.setattr(heartbeat, "ping", lambda job, what="success", body=None: sent.append((job, what, body)) or True)
    monkeypatch.setattr(alerts, "failed_units", lambda: [])
    monkeypatch.setattr(health, "evaluate", lambda s, now=None, probes=True: _verdict(
        {"what": "lever", "status": "red", "why": "down", "fix": None}))
    out = alerts.run()
    assert out["alert"] and sent[-1][:2] == ("health.alert", "fail") and "lever: down" in sent[-1][2]
    monkeypatch.setattr(health, "evaluate", lambda s, now=None, probes=True: _verdict())
    assert not alerts.run()["alert"] and sent[-1][:2] == ("health.alert", "success")


def test_ping_posts_the_body(monkeypatch):
    import httpx

    calls = []

    class R:
        status_code = 200

    monkeypatch.setenv("ZONULY_HC_HEALTH_ALERT", "https://hc-ping.example/abc")
    monkeypatch.setattr(httpx, "post", lambda url, content=None, timeout=None: calls.append(("post", url, content)) or R())
    monkeypatch.setattr(httpx, "get", lambda url, timeout=None: calls.append(("get", url, None)) or R())
    assert heartbeat.ping("health.alert", "fail", "lever is red")
    assert calls[-1] == ("post", "https://hc-ping.example/abc/fail", b"lever is red")
    assert heartbeat.ping("health.alert", "success")
    assert calls[-1] == ("get", "https://hc-ping.example/abc", None)


def test_the_alert_unit_does_not_ping_over_its_own_verdict():
    """The unit-level ExecStopPost ping would send success after the pass sent fail and clear the alarm."""
    spec = schedule.jobs()["health.alert"] if hasattr(schedule, "jobs") else None
    spec = spec or {"command": ["health", "--alert"], "minutes": [58], "budget_seconds": 300}
    units = schedule.systemd_units("health.alert", spec, user="zonuly", home="/home/zonuly")
    service = next(t for f, t in units.items() if f.endswith(".service"))
    assert "hc-ping.sh" not in service and "health --alert" in service
