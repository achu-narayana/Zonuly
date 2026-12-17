"""Whose resume is this? One profile per user (issue #103).

Until 2026-12-15 every score read one file, profile/profile.json: Tejmul's. A user who signed in saw
roles ranked against his skills. This module answers "the profile for candidate X":

    candidate 1 (OWNER)   profile/profile.json, exactly as before — nothing about the owner changes
    everyone else         their `user_profile` row, written by `put()` (the resume upload of issue #104
                          calls it; until then a fixture or `run.py users add-profile` does)

A user is found by their account uid (the session's "uid"), never by email.

Laya's abstention (github.com/NandhaKishorM/laya, the method decide.py already borrows): when the
evidence is too thin to decide, do not guess. `thin()` says why a profile cannot be scored yet, and
the API then shows "upload your resume" instead of a number.

Layering: db + resume below; userscore and the api above.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlmodel import col, select

from jobhunter import CONFIG
from jobhunter import resume as resume_mod
from jobhunter.db import Candidate, UserProfile, UserScore, get_session, init_db, utcnow

log = logging.getLogger(__name__)

OWNER = 1
_PU = ((CONFIG.get("matching") or {}).get("per_user") or {})
MIN_SKILLS = int(_PU.get("min_skills", 5))


_ready_for: set[int] = set()


def _ready() -> None:
    """init_db() once per database: it checks every table, column, trigger and index, and candidate_for_account
    runs on every page a signed-in user opens."""
    from jobhunter import db

    if id(db.engine) not in _ready_for:
        init_db()
        _ready_for.add(id(db.engine))


def profile_hash(profile: dict[str, Any]) -> str:
    """A short, stable fingerprint of a profile: it changes exactly when the profile does."""
    return hashlib.sha256(json.dumps(profile, sort_keys=True, default=str).encode()).hexdigest()[:16]


def skills_of(profile: dict[str, Any] | None) -> list[str]:
    """The profile's distinct skills, every group flattened, case-folded."""
    groups = (profile or {}).get("skills") or {}
    flat = groups if isinstance(groups, list) else [s for g in groups.values() if isinstance(g, list) for s in g]
    return list(dict.fromkeys(str(s).strip().lower() for s in flat if str(s).strip()))


def thin(profile: dict[str, Any] | None) -> str | None:
    """Why this profile cannot be scored yet (Laya: abstain, never guess), or None when it can."""
    if not profile:
        return "no resume uploaded"
    n = len(skills_of(profile))
    if n < MIN_SKILLS:
        return f"the profile lists {n} skill{'s' if n != 1 else ''}; at least {MIN_SKILLS} are needed to score fit"
    return None


def get(candidate_id: int) -> dict[str, Any] | None:
    """The profile for a candidate, or None when they have none. Never someone else's."""
    if candidate_id == OWNER:
        # the owner's file, as every module read it before #103 — but never parsed here on the fly:
        # building it calls the model, and a read path must not
        if not resume_mod.PROFILE_PATH.exists():
            return None
        return resume_mod.load_profile()
    _ready()
    with get_session() as session:
        row = session.exec(select(UserProfile).where(UserProfile.candidate_id == candidate_id)).first()
        return json.loads(row.profile_json) if row else None


def candidate_for_account(account_uid: str | None) -> int | None:
    """The candidate id a signed-in account scores as, or None when they have no profile yet."""
    if not account_uid:
        return None
    _ready()
    with get_session() as session:
        row = session.exec(select(UserProfile).where(UserProfile.account_uid == str(account_uid))).first()
        return row.candidate_id if row else None


def put(account_uid: str, profile: dict[str, Any], *, source: str = "upload") -> int:
    """Save (or replace) one account's parsed profile; returns its candidate id.

    A changed profile marks every one of that user's scores stale — and nobody else's — so the
    next scoring run redoes them (issue #103: "uploading a new resume changes that user's scores
    within one scoring run, and nobody else's")."""
    if not account_uid:
        raise ValueError("an account uid is required")
    if str(account_uid) in ("", "local", "internal"):
        raise ValueError("the owner keeps profile/profile.json; put() is for other accounts")
    _ready()
    h = profile_hash(profile)
    body = json.dumps(profile, ensure_ascii=False, default=str)
    with get_session() as session:
        row = session.exec(select(UserProfile).where(UserProfile.account_uid == str(account_uid))).first()
        if row is None:
            if session.get(Candidate, OWNER) is None:
                # candidate 1 is the owner by convention, often with no row of its own: hold the id
                # so the first user to sign in is never numbered as (and scored as) the owner
                session.add(Candidate(id=OWNER, name="owner", profile_path=None, active=True))
                session.commit()
            # a Candidate row with no name or address of its own: the snapshot is public, and the
            # profile (which has the name) lives in user_profile, which the snapshot clears
            cand = Candidate(name=f"user-{hashlib.sha256(str(account_uid).encode()).hexdigest()[:8]}",
                             profile_path=None, active=True)
            session.add(cand)
            session.commit()
            session.refresh(cand)
            row = UserProfile(candidate_id=cand.id, account_uid=str(account_uid), profile_json=body,
                              profile_hash=h, source=source)
            session.add(row)
            session.commit()
            log.info("profiles: new candidate %s", cand.id)
            return cand.id
        if row.profile_hash != h:
            row.profile_json, row.profile_hash, row.source = body, h, source
            row.updated_at = utcnow()
            session.add(row)
            stale = session.exec(select(UserScore).where(UserScore.candidate_id == row.candidate_id,
                                                         col(UserScore.stale) == False)).all()  # noqa: E712
            for s in stale:
                s.stale = True
                session.add(s)
            session.commit()
            log.info("profiles: candidate %s changed; %d scores marked stale", row.candidate_id, len(stale))
        return row.candidate_id


def source_of(account_uid: str) -> str | None:
    """Where an account's profile came from: "resume:<reader>" for an upload (#104), "cli", "upload" … or None."""
    _ready()
    with get_session() as session:
        row = session.exec(select(UserProfile).where(UserProfile.account_uid == str(account_uid))).first()
        return row.source if row else None


def users() -> list[int]:
    """Every candidate with a stored profile (the owner is not among them)."""
    _ready()
    with get_session() as session:
        return [r for r in session.exec(select(UserProfile.candidate_id).order_by(UserProfile.candidate_id)).all()]


def remove(account_uid: str) -> bool:
    """Forget one account's profile and every score made from it (the resume was deleted). The Candidate row stays,
    so the id is never given to someone else. Returns whether there was a profile."""
    if not account_uid or str(account_uid) in ("local", "internal"):
        return False
    _ready()
    with get_session() as session:
        row = session.exec(select(UserProfile).where(UserProfile.account_uid == str(account_uid))).first()
        if row is None:
            return False
        for s in session.exec(select(UserScore).where(UserScore.candidate_id == row.candidate_id)).all():
            session.delete(s)
        session.delete(row)
        session.commit()
    log.info("profiles: candidate %s removed", row.candidate_id)
    return True
