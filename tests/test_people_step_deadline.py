"""2026-12-14: the people step stops on time even when one company hangs. Its budget was only checked between
companies; one slow company held it 37 min and systemd killed the 08:05 IST tick (Healthchecks: tick.free DOWN)."""

from __future__ import annotations

import threading
import time

from jobhunter import referrals


def test_a_company_that_hangs_does_not_hold_the_step_past_its_budget(monkeypatch):
    release = threading.Event()

    def fake_people(cid, linkedin=True):
        if cid == 1:
            release.wait(30)                       # the hung company
        return {"before": [0, 0], "after": [1, 0]}

    logged = []
    monkeypatch.setattr(referrals, "people_for_company", fake_people)
    monkeypatch.setattr(referrals, "_log_run", lambda kind, out: logged.append(out))
    monkeypatch.setattr(referrals, "PEOPLE_WORKERS", 2)
    monkeypatch.setattr(referrals, "PEOPLE_OVERRUN_S", 0.5)
    monkeypatch.setattr("jobhunter.research.web.search_down", lambda: False)

    t0 = time.time()
    out = referrals.people_step(ids=[1, 2, 3], budget_s=1, linkedin=False)
    took = time.time() - t0
    release.set()

    assert took < 5, took                      # returned at budget + overrun, not when the hung company ended
    assert out["abandoned"] == 1 and "left on a slow company" in out["stopped"]
    assert sorted(out["touched"]) == [2, 3]   # the others were done
    assert logged and logged[0]["abandoned"] == 1


def test_a_normal_run_waits_for_its_workers(monkeypatch):
    monkeypatch.setattr(referrals, "people_for_company", lambda cid, linkedin=True: {"before": [0, 0], "after": [0, 0]})
    monkeypatch.setattr(referrals, "_log_run", lambda kind, out: None)
    monkeypatch.setattr("jobhunter.research.web.search_down", lambda: False)
    out = referrals.people_step(ids=[1, 2, 3, 4], budget_s=60, linkedin=False)
    assert out["companies"] == 4 and "abandoned" not in out and out["stopped"] is None
