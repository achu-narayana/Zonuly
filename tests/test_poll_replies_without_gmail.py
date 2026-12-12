"""tick.poll_replies on a machine with no Gmail password (the Oracle VM, 2026-12-13): a skip, not a failure."""

from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine

from jobhunter import db, tick
from jobhunter.outreach import followup, gmail, tracker


@pytest.fixture(autouse=True)
def _own_db(tmp_path, monkeypatch):
    """poll_replies records its time through db.get_session: a database of its own, never the live one
    (the first version of this test wrote two settings into jobhunter.db, 2026-12-13)."""
    eng = create_engine(f"sqlite:///{tmp_path / 'p.db'}")
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(db, "get_session", lambda: Session(eng))
    monkeypatch.setattr(followup, "queue", lambda: {})
    return eng


def test_no_gmail_credentials_is_a_skip_and_the_mailbox_is_not_touched(monkeypatch, _own_db):
    monkeypatch.setattr(gmail, "configured", lambda: False)
    monkeypatch.setattr(tracker, "poll", lambda: (_ for _ in ()).throw(AssertionError("must not read the inbox")))
    out = tick.poll_replies()
    assert "error" not in out and out["skipped"].startswith("no Gmail credentials")
    with Session(_own_db) as s:
        assert db.get_setting(s, "outreach:last_poll_error") == ""


def test_with_credentials_a_mailbox_failure_still_shows(monkeypatch):
    monkeypatch.setattr(gmail, "configured", lambda: True)
    monkeypatch.setattr(tracker, "poll", lambda: (_ for _ in ()).throw(RuntimeError("IMAP down")))
    assert "IMAP down" in tick.poll_replies()["error"]
