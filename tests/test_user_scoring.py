"""Issue #103: every signed-in user is scored against their OWN resume.

Before, every score read profile/profile.json (the owner's), so a frontend developer who signed in
saw roles ranked by an ML engineer's skills. These tests pin the acceptance criteria:

  * two users with different resumes get different top roles
  * a user with no (or too thin a) resume gets "upload your resume", never someone else's numbers
  * a new resume makes only that user's scores stale, and the next run changes them
  * the owner (candidate 1) is scored exactly as before
  * an empty profile never falls back to the owner's

No model is called: the judge rubric is replaced by a stub, the database is a temp file.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from jobhunter import access, api, confidence, db, fit, matcher, profiles, resume, userscore
from jobhunter.db import Company, Job, UserScore

FRONTEND = {
    "name": "Fe Dev", "headline": "Frontend engineer", "years_experience": 1,
    "summary": "Builds web interfaces in React and TypeScript",
    "target_titles": ["Frontend Engineer"],
    "skills": {"languages": ["TypeScript", "JavaScript", "HTML", "CSS"],
               "frameworks": ["React", "Next.js", "Tailwind", "Redux", "Vite"]},
    "experience": [{"title": "Frontend intern", "company": "Webco", "dates": "2025",
                    "highlights": ["Built React components with TypeScript and Tailwind CSS"]}],
}
ML = {
    "name": "Ml Dev", "headline": "Machine learning engineer", "years_experience": 1,
    "summary": "Trains models with PyTorch, builds LLM retrieval pipelines",
    "target_titles": ["Machine Learning Engineer"],
    "skills": {"languages": ["Python", "SQL"],
               "ml": ["PyTorch", "TensorFlow", "scikit-learn", "LLM", "RAG", "transformers", "pandas"]},
    "experience": [{"title": "ML intern", "company": "Dataco", "dates": "2025",
                    "highlights": ["Fine-tuned transformers in PyTorch; built a RAG pipeline over pgvector"]}],
}

FE_JD = ("We want a frontend engineer. You will build React components in TypeScript with Next.js, "
         "Tailwind CSS, Redux and Vite. Strong JavaScript, HTML and CSS.")
ML_JD = ("We want a machine learning engineer. You will train PyTorch and TensorFlow models, fine-tune "
         "transformers, build LLM RAG pipelines in Python with pandas and scikit-learn.")
OTHER_JD = "We want an accountant for payroll, tax filing, audits and ledgers. Excel required."


@pytest.fixture()
def tmpdb(tmp_path, monkeypatch):
    eng = create_engine(f"sqlite:///{tmp_path / 'u.db'}")
    SQLModel.metadata.create_all(eng)
    monkeypatch.setattr(db, "engine", eng)
    monkeypatch.setattr(userscore, "init_db", lambda: None)
    monkeypatch.setattr(profiles, "init_db", lambda: None, raising=False)
    from jobhunter import snapshot_cache
    snapshot_cache.invalidate()          # api.app keeps one response cache across tests
    # the rubric: no model. Score = how many profile skills the JD names, so it follows the resume.
    def fake_rubric(job, profile_text, yoe):
        hits = sum(1 for w in profile_text.lower().replace(",", " ").split() if len(w) > 3 and w in job.description.lower())
        return matcher.Score(score=min(100, 20 + hits * 5), reasons=[f"{hits} hits"], gaps=[], verdict="ok", breakdown={})
    monkeypatch.setattr(matcher, "score_job", fake_rubric)
    with Session(eng) as s:
        comp = Company(name="Acme")
        s.add(comp)
        s.commit()
        jobs = []
        for i in range(30):   # enough roles that the per-user percentile gate is used
            jd = (FE_JD, ML_JD, OTHER_JD)[i % 3]
            title = ("Frontend Engineer", "Machine Learning Engineer", "Accountant")[i % 3]
            j = Job(company_id=comp.id, company_name="Acme", title=title, description=jd, location="Remote - India",
                    url=f"https://acme.test/{i}", source="greenhouse", fingerprint=f"fp{i}")
            s.add(j)
            jobs.append(j)
        s.commit()
        ids = {"fe": [j.id for j in jobs if j.title.startswith("Frontend")],
               "ml": [j.id for j in jobs if j.title.startswith("Machine")]}
    return SimpleNamespace(engine=eng, ids=ids)


def _req(uid: str | None, email: str = "user@example.test"):
    return SimpleNamespace(headers={"cookie": f"uid={uid}" if uid else ""}, _uid=uid, _email=email)


@pytest.fixture()
def signed_in(monkeypatch):
    """Requests carry a uid in a stand-in header; access.session_user reads it (no real cookie signing)."""
    def fake_session(headers):
        raw = headers.get("cookie") or ""
        return {"uid": raw.split("=", 1)[1], "email": f"{raw.split('=', 1)[1]}@example.test"} if raw else None
    monkeypatch.setattr(access, "session_user", fake_session)
    monkeypatch.setattr(access, "PUBLIC", True)
    from jobhunter.accounts import reports
    monkeypatch.setattr(reports, "admins", lambda: {"boss@example.test"})


def _roles(uid):
    return api.list_roles(sort="selection", market="all", band=None, q=None, include_closed=False,
                          limit=50, offset=0, request=_req(uid))


def test_two_resumes_get_two_different_top_roles(tmpdb, signed_in):
    fe = profiles.put("acct-fe", FRONTEND)
    ml = profiles.put("acct-ml", ML)
    assert fe != ml and profiles.OWNER not in (fe, ml)
    for c in (fe, ml):
        out = userscore.score_user(c, rubric=5)
        assert out["selection"] > 0, out

    fe_items, ml_items = _roles("acct-fe")["items"], _roles("acct-ml")["items"]
    assert fe_items and ml_items
    assert all(r["personal"] for r in fe_items + ml_items)
    assert fe_items[0]["id"] in tmpdb.ids["fe"]
    assert ml_items[0]["id"] in tmpdb.ids["ml"]
    # the owner's Job columns were never written
    with Session(tmpdb.engine) as s:
        assert all(j.selection_score is None and j.match_score is None for j in s.exec(select(Job)).all())


def test_no_resume_means_upload_your_resume_and_no_numbers(tmpdb, signed_in):
    out = _roles("acct-nobody")
    assert out["needs_resume"] is True and out["items"] == [] and out["message"] == api.UPLOAD_RESUME
    brief = api.role_brief(tmpdb.ids["fe"][0], request=_req("acct-nobody"))
    assert brief["needs_resume"] is True and brief["brief"] is None
    assert brief["role"]["score"] is None and brief["role"]["match_score"] is None


def test_a_thin_resume_is_refused_not_guessed(tmpdb, signed_in):
    cid = profiles.put("acct-thin", {"name": "T", "skills": {"x": ["Python", "SQL"]}})
    assert "skills" in (profiles.thin(profiles.get(cid)) or "")
    assert userscore.score_user(cid)["skipped"]
    assert _roles("acct-thin")["needs_resume"] is True


def test_a_new_resume_stales_only_that_users_scores_and_rescoring_changes_them(tmpdb, signed_in):
    a = profiles.put("acct-a", FRONTEND)
    b = profiles.put("acct-b", ML)
    userscore.score_user(a, rubric=0)
    userscore.score_user(b, rubric=0)
    top_before = _roles("acct-a")["items"][0]["id"]
    assert top_before in tmpdb.ids["fe"]

    assert profiles.put("acct-a", ML) == a           # same account, same candidate, new resume
    with Session(tmpdb.engine) as s:
        rows = s.exec(select(UserScore)).all()
        assert all(r.stale for r in rows if r.candidate_id == a)
        assert not any(r.stale for r in rows if r.candidate_id == b)
    assert _roles("acct-a").get("scoring_pending") is True   # stale rows are never shown

    userscore.score_user(a, rubric=0)
    assert _roles("acct-a")["items"][0]["id"] in tmpdb.ids["ml"]


def test_role_brief_maps_needs_against_the_users_own_resume(tmpdb, signed_in):
    fe = profiles.put("acct-fe", FRONTEND)
    userscore.score_user(fe, rubric=0)
    jid = tmpdb.ids["fe"][0]
    out = api.role_brief(jid, request=_req("acct-fe"))
    assert out["personal"] is True and out["selection"] is not None
    assert out["brief"]["stored"] is False and out["role"]["synthesis"] is None


def test_the_owner_and_admins_see_the_job_row_as_before(tmpdb, signed_in, monkeypatch):
    monkeypatch.setattr(access, "PUBLIC", False)
    assert api._score_viewer(_req(None)) == ("owner", None)
    assert api._score_viewer(SimpleNamespace(headers={"cookie": "uid=boss"})) == ("owner", None)
    assert api._score_viewer(SimpleNamespace(headers={"cookie": "uid=local"})) == ("owner", None)
    monkeypatch.setattr(access, "PUBLIC", True)
    assert api._score_viewer(_req(None)) == ("anon", None)
    assert userscore.score_user(profiles.OWNER)["skipped"]
    with pytest.raises(ValueError):
        profiles.put("local", FRONTEND)


def test_owner_parity_passing_the_owners_profile_changes_nothing(tmpdb, monkeypatch):
    monkeypatch.setattr(resume, "load_profile", lambda *a, **k: FRONTEND)
    with Session(tmpdb.engine) as s:
        job = s.get(Job, tmpdb.ids["fe"][0])
        comp = s.get(Company, job.company_id)
        job.embed_sim, job.match_score = 0.4, 70
        a = confidence.compute(job, comp)
        b = confidence.compute(job, comp, profile=FRONTEND, lexical=0.4, match=70)
    assert (a.score, a.band, a.market) == (b.score, b.band, b.market)


def test_an_empty_profile_never_borrows_the_owners(monkeypatch):
    monkeypatch.setattr(resume, "load_profile", lambda *a, **k: ML)
    assert fit.profile_terms({}) == set()
    assert "PyTorch" not in resume.embedding_text({})
    assert "PyTorch" not in resume.profile_summary({})


def test_over_http_the_jobs_and_roles_pages_are_personal(tmpdb, signed_in):
    from fastapi.testclient import TestClient

    fe = profiles.put("acct-fe", FRONTEND)
    userscore.score_user(fe, rubric=3)
    c = TestClient(api.app)
    roles = c.get("/api/roles", headers={"cookie": "uid=acct-fe"}).json()
    assert roles["personal"] is True and roles["items"][0]["id"] in tmpdb.ids["fe"]
    jobs = c.get("/api/jobs", headers={"cookie": "uid=acct-fe"}).json()
    assert jobs["personal"] is True
    scored = [j for j in jobs["items"] if j["match_score"] is not None]
    assert scored and all(j["personal"] for j in jobs["items"])
    nobody = c.get("/api/jobs", headers={"cookie": "uid=acct-none"}).json()
    assert nobody["needs_resume"] is True
    assert all(j["match_score"] is None and j["embed_sim"] is None for j in nobody["items"])


def test_the_public_cache_never_hands_one_users_scores_to_anyone_else(tmpdb, signed_in):
    from fastapi.testclient import TestClient

    fe = profiles.put("acct-fe", FRONTEND)
    userscore.score_user(fe, rubric=0)
    c = TestClient(api.app)
    url = "/api/roles?sort=selection&market=all&limit=20"
    anon = c.get(url)                                           # the public answer, cached for everyone
    mine = c.get(url, headers={"cookie": "uid=acct-fe"})
    assert mine.json()["personal"] is True                      # not the anonymous answer from the cache
    assert mine.headers["cache-control"] == "private, no-store"
    assert "x-snapshot-cache" not in mine.headers
    again = c.get(url)                                          # and the user's answer was never kept
    assert again.json().get("personal") is not True
    assert anon.headers["cache-control"].startswith("public")


def test_a_stored_owner_brief_is_never_shown_or_scored_as_a_users(tmpdb, signed_in):
    """The job carries the owner's stored brief (mapped against ML skills). A frontend user sees, and
    is scored on, a brief mapped against THEIR resume — different coverage, different covered needs."""
    import json as _json

    from jobhunter import needs

    with Session(tmpdb.engine) as s:
        job = s.get(Job, tmpdb.ids["fe"][0])
        comp = s.get(Company, job.company_id)
        owner_brief = needs.build_brief(job, comp, profile=ML)
        job.needs_brief = _json.dumps(owner_brief)
        s.add(job)
        s.commit()
        s.refresh(job)
        fe_brief = needs.build_brief(job, comp, profile=FRONTEND)
        assert fe_brief["coverage"] != owner_brief["coverage"]
        fe_sel = confidence.compute(job, comp, profile=FRONTEND, lexical=0.5, match=None)
        ml_sel = confidence.compute(job, comp, profile=ML, lexical=0.5, match=None)
    assert fe_sel.as_dict() != ml_sel.as_dict()            # the gap/skills terms follow the profile

    fe = profiles.put("acct-fe", FRONTEND)
    userscore.score_user(fe, rubric=0)
    out = api.role_brief(tmpdb.ids["fe"][0], request=_req("acct-fe"))
    assert out["brief"]["coverage"] == fe_brief["coverage"]
    assert out["brief"]["coverage"] != owner_brief["coverage"]
    assert out["brief"].get("stored") is False


def test_the_single_job_page_shows_the_users_fit_not_the_owners(tmpdb, signed_in):
    with Session(tmpdb.engine) as s:
        job = s.get(Job, tmpdb.ids["ml"][0])
        job.match_score, job.embed_sim = 99, 0.9            # the owner's numbers on the shared row
        s.add(job)
        s.commit()
    nobody = api.get_job(tmpdb.ids["ml"][0], request=_req("acct-none"))
    assert nobody["needs_resume"] is True and nobody["match_score"] is None and nobody["embed_sim"] is None
    fe = profiles.put("acct-fe", FRONTEND)
    userscore.score_user(fe, rubric=0)
    mine = api.get_job(tmpdb.ids["ml"][0], request=_req("acct-fe"))
    assert mine["personal"] is True and mine["match_score"] != 99 and mine["embed_sim"] != 0.9
    assert api.get_job(tmpdb.ids["ml"][0], request=_req(None))["match_score"] == 99   # the owner, unchanged
