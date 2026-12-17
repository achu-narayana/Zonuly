"""Score every user against their own resume (issue #103).

The owner's scores live on the shared Job row (matcher.py writes embed_sim and match_score,
confidence.py writes selection_*). Those columns stay exactly as they are. Every other user is
scored here, into `user_score`, with the SAME engines and their own profile:

    1. lexical gate   fit.score over the newest open roles, against THIS user's resume terms — free
    2. their gate     the user's own percentile of those scores (matcher's rule, their distribution):
                      a percentile over everyone's scores would be arithmetic on someone else's resume
    3. rubric         the judge rubric (matcher.score_job, OpenRouter :free) on their top slice only,
                      `matching.per_user.rubric_per_run` calls a run — per-user scoring multiplies calls
    4. selection      confidence.compute with their profile: the brief's gap coverage, the skills term's
                      lexical fit and rubric are theirs; pay, remote, fresher level, recency, company
                      and referrers are read from the shared row, as for the owner

A profile too thin to score (profiles.thin) gets nothing — Laya's abstention. A changed profile
(profiles.put marks the rows stale) is redone in full on the next run, rubric included.

Nothing here writes to Job. Layering: profiles, fit, matcher, confidence below; api and run.py above.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlmodel import col, select

from jobhunter import CONFIG, fit, profiles
from jobhunter import resume as resume_mod
from jobhunter.db import Company, Job, UserScore, get_session, init_db, utcnow

log = logging.getLogger(__name__)

_M = CONFIG.get("matching") or {}
_PU = _M.get("per_user") or {}
PREFILTER = float(_M.get("fit_prefilter", 0.02))
PREFILTER_PCT = _M.get("fit_prefilter_percentile", 70)
HIGH_MATCH = int(_M.get("high_match_threshold", 65))
POOL = int(_PU.get("pool", 1500))
SELECTION_TOP = int(_PU.get("selection_top", 300))
RUBRIC_PER_RUN = int(_PU.get("rubric_per_run", 10))


def gate(scores: list[float]) -> float:
    """The user's own cut-off: the configured percentile of THEIR lexical scores, floored by the
    absolute minimum — matcher.prefilter_threshold's rule, on one user's distribution."""
    if not PREFILTER_PCT or len(scores) < 20:
        return PREFILTER
    s = sorted(scores)
    idx = min(len(s) - 1, int(len(s) * float(PREFILTER_PCT) / 100))
    return max(PREFILTER, round(s[idx], 4))


def _open_jobs(session, limit: int) -> list[Job]:
    """The newest open roles: the pool every user is scored over."""
    return list(session.exec(select(Job).where(col(Job.closed_at).is_(None))
                             .order_by(col(Job.scraped_at).desc(), col(Job.id).desc()).limit(limit)).all())


def score_user(candidate_id: int, *, rubric: int | None = None, pool: int | None = None,
               selection_top: int | None = None, budget_s: float | None = None) -> dict[str, Any]:
    """Score one user against their own profile into user_score. Returns what was done.

    `rubric` overrides `matching.per_user.rubric_per_run` (0 = no model call at all)."""
    from jobhunter import confidence, matcher

    init_db()
    t0 = time.time()
    out: dict[str, Any] = {"candidate_id": candidate_id, "pool": 0, "gated": 0, "rubric": 0,
                           "rubric_failed": 0, "selection": 0, "kept_rubric": 0}
    if candidate_id == profiles.OWNER:
        out["skipped"] = "the owner is scored on the Job row (matcher + confidence)"
        return out
    profile = profiles.get(candidate_id)
    why = profiles.thin(profile)
    if why:
        out["skipped"] = why
        return out
    h = profiles.profile_hash(profile)
    terms = fit.profile_terms(profile)
    profile_text = resume_mod.profile_summary(profile)
    yoe = profile.get("years_experience") or 1
    rubric_left = RUBRIC_PER_RUN if rubric is None else int(rubric)
    sel_top = SELECTION_TOP if selection_top is None else int(selection_top)

    with get_session() as session:
        jobs = _open_jobs(session, POOL if pool is None else int(pool))
        out["pool"] = len(jobs)
        existing = {s.job_id: s for s in session.exec(
            select(UserScore).where(UserScore.candidate_id == candidate_id)).all()}

        # 1-2: the free lexical gate, then this user's own percentile
        lex = {j.id: fit.score_job(j, terms) for j in jobs}
        cut = gate(list(lex.values()))
        gated = sorted((j for j in jobs if lex[j.id] >= cut), key=lambda j: (-lex[j.id], -(j.id or 0)))[:sel_top]
        out["gated"], out["gate"] = len(gated), cut
        gated_ids = {j.id for j in gated}

        companies = {c.id: c for c in session.exec(
            select(Company).where(col(Company.id).in_({j.company_id for j in gated if j.company_id}))).all()} \
            if gated else {}
        refs = confidence.referral_index(session)
        anywhere: dict[int, int] = {}
        for cid, ra in session.exec(select(Job.company_id, Job.remote_anywhere)).all():
            if cid and ra:
                anywhere[cid] = anywhere.get(cid, 0) + 1

        dirty = 0
        for job in jobs:
            row = existing.get(job.id)
            if row is None:
                row = UserScore(candidate_id=candidate_id, job_id=job.id, profile_hash=h)
            fresh_profile = row.profile_hash == h and not row.stale
            if not fresh_profile:
                # a new resume: nothing computed from the old one survives, the rubric included
                row.match_score = row.match_reasons = row.skill_gaps = None
                row.selection_score = row.selection_band = row.selection_market = row.selection_why = None
            row.profile_hash, row.stale, row.lexical = h, False, lex[job.id]
            if job.id not in gated_ids:
                # below this user's gate: no selection score — Best bets shows only what passed
                row.selection_score = row.selection_band = row.selection_market = row.selection_why = None
            row.scored_at = utcnow()
            session.add(row)
            existing[job.id] = row
            dirty += 1
            if dirty >= 500:
                session.commit()
                dirty = 0
        session.commit()

        # 3: the judge rubric on the user's top slice — only roles without one for THIS profile
        for job in gated:
            if rubric_left <= 0 or (budget_s is not None and time.time() - t0 > budget_s):
                break
            row = existing[job.id]
            if row.match_score is not None:
                out["kept_rubric"] += 1
                continue
            res = matcher.score_job(job, profile_text, yoe)
            rubric_left -= 1
            if res is None:
                out["rubric_failed"] += 1
                continue
            row.match_score = res.score
            row.match_reasons = json.dumps({"reasons": res.reasons, "verdict": res.verdict,
                                            "breakdown": res.breakdown})
            row.skill_gaps = json.dumps(res.gaps)
            session.add(row)
            session.commit()          # per call: the rubric is slow and a run may be cut short
            out["rubric"] += 1

        # 4: the selection score, with this user's brief coverage, lexical fit and rubric
        for job in gated:
            if budget_s is not None and time.time() - t0 > budget_s:
                out["cut_short"] = True
                break
            row = existing[job.id]
            comp = companies.get(job.company_id) if job.company_id else None
            sel = confidence.compute(job, comp, ref=refs.get(job.company_id or -1, {}),
                                     anywhere_roles=anywhere.get(job.company_id or -1, 0),
                                     profile=profile, lexical=row.lexical, match=row.match_score)
            row.selection_score, row.selection_band, row.selection_market = sel.score, sel.band, sel.market
            row.selection_why = json.dumps(sel.as_dict(), default=str)[:30000]
            session.add(row)
            out["selection"] += 1
            dirty += 1
            if dirty >= 300:
                session.commit()
                dirty = 0
        session.commit()
    out["seconds"] = round(time.time() - t0, 1)
    log.info("userscore: %s", out)
    return out


def score_all(*, rubric: int | None = None, budget_s: float | None = None) -> list[dict[str, Any]]:
    """Score every user with a stored profile (stale ones first: a new resume should not wait)."""
    init_db()
    with get_session() as session:
        stale = set(session.exec(select(UserScore.candidate_id).where(col(UserScore.stale) == True)).all())  # noqa: E712
    ids = sorted(profiles.users(), key=lambda c: (c not in stale, c))
    t0 = time.time()
    done = []
    for cid in ids:
        left = None if budget_s is None else budget_s - (time.time() - t0)
        if left is not None and left <= 0:
            break
        done.append(score_user(cid, rubric=rubric, budget_s=left))
    return done


def has_scores(candidate_id: int) -> bool:
    """Whether a user has any current (not stale) score to show."""
    with get_session() as session:
        return session.exec(select(UserScore.id).where(UserScore.candidate_id == candidate_id,
                                                       col(UserScore.stale) == False)  # noqa: E712
                            .limit(1)).first() is not None
