"""Issue #104: a signed-in user uploads their resume and their profile is filled from it.

The acceptance criteria, as tests (no model call — the parse is a stub; no live database, accounts or files):

  * a text PDF and a .docx are read (LiteParse for the PDF, links included)
  * a scanned / image-only PDF gets "please upload a text PDF", never an empty or invented profile
  * a file that is not a resume (an invoice, random text) is refused before any model sees it
  * the type comes from the bytes, not the name; oversize, old .doc and damaged uploads are refused
  * nothing the text does not contain survives (an invented skill or employer is dropped)
  * corrections are kept apart from the parse and survive a re-upload
  * delete removes the file, the record, and the profile and scores
  * the user is scored at once, and again after a restart wipes the website's database
  * resume text never reaches the log
"""
from __future__ import annotations

import base64
import io
import logging

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from jobhunter import api, llm, resume_file
from jobhunter.accounts import reports, resumes
from jobhunter.db import UserProfile, UserScore
from tests.test_user_scoring import signed_in, tmpdb  # noqa: F401 — the fixtures

SECRET = "Zyxwvut Qwertyson"   # a name no log line may ever contain

LINES = [
    SECRET, "zyx@example.test | +91 98765 43210 | github.com/zyxq",
    "SUMMARY", "Frontend engineer who builds web interfaces in React and TypeScript.",
    "EXPERIENCE", "Frontend Intern, Webco (2025)",
    "Built React components with TypeScript, Tailwind CSS and Next.js; shipped a Redux store and a Vite build.",
    "EDUCATION", "B.Tech Computer Science, Example Institute of Technology, 2022-2026",
    "PROJECTS", "Shopfront: a Next.js storefront in TypeScript with Tailwind CSS.",
    "SKILLS", "TypeScript, JavaScript, HTML, CSS, React, Next.js, Tailwind, Redux, Vite",
]
TEXT = "\n".join(LINES)


def _pdf(lines: list[str], link: str | None = None) -> bytes:
    """A real one-page text PDF (Helvetica, one line each), optionally with a link annotation."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = "BT /F1 10 Tf 14 TL 50 780 Td " + " ".join(f"({esc(ln)}) Tj T*" for ln in lines) + " ET"
    annots = "/Annots [5 0 R]" if link else ""
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        f"/Resources << /Font << /F1 6 0 R >> >> {annots} >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        f"<< /Type /Annot /Subtype /Link /Rect [50 700 300 720] /A << /S /URI /URI ({link}) >> >>" if link
        else "<< >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for o in offsets:
        out.write(f"{o:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def _docx(lines: list[str], link: str | None = None) -> bytes:
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    d = docx.Document()
    for ln in lines:
        d.add_paragraph(ln)
    if link:
        d.part.relate_to(link, RT.HYPERLINK, is_external=True)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


PARSED = {   # what the stub "model" answers: one invented skill and one invented employer among the real ones
    "name": SECRET, "email": "zyx@example.test", "phone": "+91 98765 43210", "links": ["https://github.com/zyxq"],
    "headline": "Frontend engineer", "summary": "Builds web interfaces in React and TypeScript.",
    "years_experience": 1,
    "education": [{"degree": "B.Tech Computer Science", "institution": "Example Institute of Technology",
                   "years": "2022-2026", "grade": None}],
    "experience": [{"title": "Frontend Intern", "company": "Webco", "dates": "2025",
                    "highlights": ["Built React components with TypeScript"]},
                   {"title": "Staff Engineer", "company": "Googolplex Corp", "dates": "2019", "highlights": []}],
    "projects": [{"name": "Shopfront", "description": "storefront", "tech": ["Next.js", "Tailwind"], "url": None}],
    "skills": {"languages": ["TypeScript", "JavaScript", "HTML", "CSS"],
               "backend": ["Kubernetes"], "other": ["React", "Next.js", "Tailwind", "Redux", "Vite"]},
    "strengths": ["ships UI"], "target_titles": ["Frontend Engineer", "Quantum Physicist"],
}


@pytest.fixture()
def world(tmpdb, signed_in, tmp_path, monkeypatch):  # noqa: F811 — the imported fixtures
    """A temp database with roles (from #103's tests), temp accounts / files, and a stub model."""
    monkeypatch.setenv("ZONULY_RESUME_SCORE_INLINE", "1")
    reports.set_store(reports.SqliteReports(tmp_path / "accounts.db", tmp_path / "files"))
    resumes.set_store(resumes.SqliteResumes(tmp_path / "accounts.db"))
    resumes._uploads.clear()
    calls = []

    def fake_chat_json(prompt, system=None, **kw):
        calls.append(kw)
        return {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in PARSED.items()}

    monkeypatch.setattr(llm, "chat_json", fake_chat_json)
    yield {"files": tmp_path / "files", "calls": calls, "db": tmpdb}
    reports.set_store(None)


def _put(c, data: bytes, name="cv.pdf", uid="acct-fe"):
    return c.put("/api/auth/resume", headers={"cookie": f"uid={uid}"},
                 json={"name": name, "data": "data:application/octet-stream;base64," + base64.b64encode(data).decode()})


# ---------------------------------------------------------------- reading files

def test_a_text_pdf_is_read_with_its_links():
    out = resume_file.extract(_pdf(LINES, link="https://github.com/zyxq"))
    assert out["kind"] == "pdf" and out["extractor"] in ("liteparse", "pypdf")
    assert "React components" in out["text"] and "https://github.com/zyxq" in out["text"]


def test_liteparse_is_the_pdf_reader():
    pytest.importorskip("liteparse")
    assert resume_file.extract(_pdf(LINES))["extractor"] == "liteparse"


def test_pypdf_reads_when_liteparse_is_missing(monkeypatch):
    def boom(data):
        raise ImportError("no liteparse wheel")
    monkeypatch.setattr(resume_file, "_pdf_liteparse", boom)
    assert resume_file.extract(_pdf(LINES))["extractor"] == "pypdf"


def test_a_docx_is_read_with_its_links():
    out = resume_file.extract(_docx(LINES, link="https://zyxq.dev"))
    assert out["kind"] == "docx" and "Shopfront" in out["text"] and "https://zyxq.dev" in out["text"]


def test_a_scanned_pdf_is_refused_with_a_clear_message():
    with pytest.raises(resume_file.ResumeFileError) as e:
        resume_file.extract(_pdf([]))                         # a page with no text layer: an image, for us
    assert e.value.code == "scanned" and "text PDF" in str(e.value)


@pytest.mark.parametrize("data,code", [
    (_pdf(["INVOICE", "Bill to: Acme Ltd", "Amount due: 5000", "Subtotal 4000", "GSTIN 29ABCDE",
           "Payment terms: 30 days"] * 6), "not_resume"),
    (("The quick brown fox jumps over the lazy dog. " * 30).encode(), "not_resume"),
    (b"hello", "too_short"),
    (b"\xd0\xcf\x11\xe0" + b"\0" * 600, "unsupported"),       # an old binary .doc
    (b"\x89PNG\r\n\x1a\n" + b"\0" * 600, "unsupported"),       # an image, whatever its name says
    (b"%PDF-" + b"x" * (resume_file.MAX_BYTES + 1), "too_large"),
], ids=["invoice", "prose", "tiny", "old-doc", "png", "oversize"])
def test_what_is_not_a_readable_resume_is_refused_before_any_model(data, code):
    with pytest.raises(resume_file.ResumeFileError) as e:
        resume_file.extract(data)
    assert e.value.code == code


def test_grounding_drops_what_the_text_does_not_contain():
    p, dropped = resume_file.ground(PARSED, TEXT)
    skills = [s for g in p["skills"].values() for s in g]
    assert "Kubernetes" not in skills and "React" in skills and "TypeScript" in skills
    assert [e["company"] for e in p["experience"]] == ["Webco"]
    assert p["target_titles"] == ["Frontend Engineer"]
    assert {"skill:Kubernetes", "experience:Googolplex Corp", "title:Quantum Physicist"} <= set(dropped)


# ---------------------------------------------------------------- the API, end to end

def test_upload_fills_the_profile_and_scores_the_user(world):
    c = TestClient(api.app)
    r = _put(c, _pdf(LINES, link="https://github.com/zyxq"))
    assert r.status_code == 200, r.text
    body = r.json()
    prof = body["profile"]
    assert prof["name"] == SECRET and prof["experience"][0]["company"] == "Webco"
    assert "Kubernetes" not in str(prof["skills"]) and prof["education"]
    assert "email" not in prof and "phone" not in prof              # not kept: scoring does not need them
    assert body["resume"]["kind"] == "pdf" and body["resume"]["name"] == "cv.pdf"
    assert world["calls"] and world["calls"][0]["log_raw"] is False
    stored = list((world["files"] / "resumes").iterdir())
    assert len(stored) == 1
    with Session(world["db"].engine) as s:
        assert s.exec(select(UserProfile)).first() is not None
        assert s.exec(select(UserScore).where(UserScore.selection_score != None)).first() is not None  # noqa: E711
    roles = c.get("/api/roles", headers={"cookie": "uid=acct-fe"}).json()
    assert roles["personal"] and roles["items"][0]["id"] in world["db"].ids["fe"]
    assert c.get("/api/auth/resume", headers={"cookie": "uid=acct-fe"}).json()["scoring"] == "ready"


def test_a_docx_upload_works(world):
    r = _put(TestClient(api.app), _docx(LINES), name="cv.docx")
    assert r.status_code == 200 and r.json()["resume"]["kind"] == "docx"


@pytest.mark.parametrize("data,code", [(_pdf([]), "scanned"), (b"hello there", "too_short")],
                         ids=["scanned", "tiny"])
def test_refusals_say_why_and_cost_no_model_call(world, data, code):
    r = _put(TestClient(api.app), data)
    assert r.status_code == 422 and r.headers["x-error-code"] == code and r.json()["detail"]
    assert world["calls"] == []
    assert TestClient(api.app).get("/api/auth/resume", headers={"cookie": "uid=acct-fe"}).json() == {"resume": None}


def test_signed_out_and_the_internal_session_cannot_upload(world):
    c = TestClient(api.app)
    assert c.put("/api/auth/resume", json={"data": "eA=="}).status_code == 401
    assert _put(c, _pdf(LINES), uid="internal").status_code == 401


def test_corrections_are_kept_apart_and_survive_a_reupload(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    mine = {"languages": ["TypeScript", "Rust"], "other": ["React"]}
    r = c.patch("/api/auth/resume", headers=h, json={"fields": {"skills": mine, "headline": "UI engineer"}})
    assert r.status_code == 200 and r.json()["profile"]["skills"] == mine
    assert r.json()["edited"] == ["headline", "skills"]
    assert r.json()["parsed"]["headline"] == "Frontend engineer"     # the parse is still there, untouched

    first_file = next((world["files"] / "resumes").iterdir())
    again = _put(c, _docx(LINES), name="cv2.docx").json()
    assert again["profile"]["skills"] == mine and again["profile"]["headline"] == "UI engineer"
    left = list((world["files"] / "resumes").iterdir())
    assert len(left) == 1 and left[0] != first_file                    # the old file went once the new one was in

    back = c.patch("/api/auth/resume", headers=h, json={"fields": {"headline": None}}).json()
    assert back["profile"]["headline"] == "Frontend engineer" and back["edited"] == ["skills"]
    assert c.patch("/api/auth/resume", headers=h, json={"fields": {"email": "x@y.z"}}).status_code == 422
    assert c.patch("/api/auth/resume", headers=h, json={"fields": {"skills": ["not", "a", "dict"]}}).status_code == 422


def test_a_correction_rescores_the_user(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    assert c.get("/api/roles", headers=h).json()["items"][0]["id"] in world["db"].ids["fe"]
    ml = {"ml": ["PyTorch", "TensorFlow", "transformers", "LLM", "RAG", "pandas", "scikit-learn", "Python"]}
    c.patch("/api/auth/resume", headers=h, json={"fields": {
        "skills": ml, "headline": "Machine learning engineer", "summary": "Trains PyTorch models, builds LLM RAG",
        "experience": [{"title": "ML Intern", "company": "Webco", "dates": "2025",
                        "highlights": ["Fine-tuned transformers in PyTorch"]}], "projects": []}})
    assert c.get("/api/roles", headers=h).json()["items"][0]["id"] in world["db"].ids["ml"]


def test_delete_removes_the_file_the_record_and_the_scores(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    r = c.delete("/api/auth/resume", headers=h)
    assert r.status_code == 200 and r.json()["deleted"] is True
    assert list((world["files"] / "resumes").iterdir()) == []
    assert c.get("/api/auth/resume", headers=h).json() == {"resume": None}
    with Session(world["db"].engine) as s:
        assert s.exec(select(UserProfile)).first() is None and s.exec(select(UserScore)).first() is None
    assert c.get("/api/roles", headers=h).json()["needs_resume"] is True


def test_after_a_restart_the_stored_resume_refills_the_profile_and_scores(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    with Session(world["db"].engine) as s:                  # the website restarts: /tmp holds a fresh snapshot
        for row in s.exec(select(UserScore)).all() + s.exec(select(UserProfile)).all():
            s.delete(row)
        s.commit()
    resumes._known.clear()
    roles = c.get("/api/roles", headers=h).json()
    assert roles.get("needs_resume") is not True and roles["items"]
    assert len(world["calls"]) == 1                          # refilled from the record: no second model call


def test_uploads_are_rate_limited(world, monkeypatch):
    monkeypatch.setattr(resumes, "UPLOADS_PER_HOUR", 2)
    c = TestClient(api.app)
    assert [_put(c, _pdf(LINES)).status_code for _ in range(3)] == [200, 200, 429]


def test_a_damaged_or_oversize_upload_is_refused(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    assert c.put("/api/auth/resume", headers=h, json={"data": "not base64!!"}).status_code == 422
    big = "A" * ((resume_file.MAX_BYTES * 4) // 3 + 100)
    r = c.put("/api/auth/resume", headers=h, json={"data": big})
    assert r.status_code == 422 and r.headers["x-error-code"] == "too_large"


def test_a_dead_model_is_try_again_not_an_empty_profile(world, monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: None)
    r = _put(TestClient(api.app), _pdf(LINES))
    assert r.status_code == 503 and r.headers["x-error-code"] == "model_unavailable"
    folder = world["files"] / "resumes"
    assert not folder.exists() or list(folder.iterdir()) == []           # nothing stored for a failed parse


def test_the_resume_text_never_reaches_the_log(world, caplog):
    caplog.set_level(logging.DEBUG)
    c = TestClient(api.app)
    _put(c, _pdf(LINES))
    c.patch("/api/auth/resume", headers={"cookie": "uid=acct-fe"}, json={"fields": {"headline": "x"}})
    _put(c, b"hello")
    assert SECRET not in caplog.text and "React components" not in caplog.text


def test_the_records_are_stored_compressed_and_small():
    rec = {"parsed": PARSED, "edits": {}, "file": {"key": "resumes/" + "a" * 32 + ".pdf"}}
    packed = resumes._pack(rec)
    assert packed.startswith("z:") and len(packed) < resumes.DATA_MAX and resumes._unpack(packed) == rec


def test_a_change_during_a_scoring_run_is_scored_too(world, monkeypatch):
    """A correction saved while the user's scoring run is still going must get a run of its own."""
    import threading

    from jobhunter import userscore

    monkeypatch.delenv("ZONULY_RESUME_SCORE_INLINE")
    gate, seen, real = threading.Event(), [], userscore.score_user

    def slow(cid, **kw):
        from jobhunter import profiles
        seen.append(profiles.get(cid).get("headline"))
        if len(seen) == 1:
            gate.wait(10)                                    # the first run is still going...
        return real(cid, **kw)

    monkeypatch.setattr(userscore, "score_user", slow)
    c = TestClient(api.app)
    _put(c, _pdf(LINES))
    c.patch("/api/auth/resume", headers={"cookie": "uid=acct-fe"}, json={"fields": {"headline": "Changed"}})
    gate.set()                                               # ...and the change came in during it
    for _ in range(100):
        if not resumes._running and len(seen) >= 2:
            break
        threading.Event().wait(0.05)
    assert seen[-1] == "Changed" and not resumes._running


def test_corrections_must_have_the_right_shape(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    for bad in ({"experience": ["just a string"]}, {"experience": [{"company": {"nested": 1}}]},
                {"education": [{"evil": "x"}]}, {"links": [1, 2]}, {"years_experience": "ten"},
                {"skills": {"x": [1]}}):
        assert c.patch("/api/auth/resume", headers=h, json={"fields": bad}).status_code == 422, bad
    ok = c.patch("/api/auth/resume", headers=h, json={"fields": {
        "experience": [{"title": " Dev ", "company": "Webco", "dates": "2025", "highlights": ["a", " ", "b"]},
                       {"title": "", "company": ""}],
        "target_titles": ["Frontend Engineer", ""], "years_experience": 2}})
    assert ok.status_code == 200
    prof = ok.json()["profile"]
    assert prof["experience"] == [{"title": "Dev", "company": "Webco", "dates": "2025", "highlights": ["a", "b"]}]
    assert prof["target_titles"] == ["Frontend Engineer"] and prof["years_experience"] == 2


def test_a_real_resume_in_an_unusual_layout_is_not_turned_away():
    for text in [
        "A S H A  R A O\nE X P E R I E N C E\nData Analyst, Foo Ltd, 2024. Built dashboards in Power BI and SQL.\n"
        "E D U C A T I O N\nB.Sc Statistics, Some University\n" * 3,
        "Asha Rao\nWork History\nData Analyst - Foo Ltd (2024): built dashboards with SQL and Python.\n"
        "Academic Background\nB.Sc Statistics, Some University, 2020-2023\n" * 3,
        "Asha Rao, data analyst. linkedin.com/in/asharao. I worked at Foo Ltd as a data analyst in 2024 building "
        "SQL dashboards, and studied statistics at Some University.\n" * 4,
    ]:
        assert resume_file.not_a_resume(text) is None, text[:40]
    assert resume_file.not_a_resume("Preheat the oven. Mix flour and butter. Bake 25 minutes. " * 10)


def test_the_model_never_sees_the_email_or_phone(world, monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "chat_json", lambda prompt, *a, **k: seen.append(prompt) or dict(PARSED))
    _put(TestClient(api.app), _pdf(LINES))
    assert seen and "zyx@example.test" not in seen[0] and "98765" not in seen[0] and "[email]" in seen[0]


def test_short_names_are_not_found_inside_longer_words():
    hay = " " + resume_file._norm("I write JavaScript and like good food; NextJS too") + " "
    assert not resume_file._in("Java", hay) and not resume_file._in("Go", hay)
    assert resume_file._in("JavaScript", hay) and resume_file._in("Next.js", hay)


def test_a_failing_store_is_not_asked_on_every_page(world, monkeypatch):
    from jobhunter.accounts.store import StoreError

    calls = []

    class Down:
        def get(self, uid, request=None):
            calls.append(uid)
            raise StoreError("no table ZonulyResumes")

    resumes.set_store(Down())
    c = TestClient(api.app)
    for _ in range(3):
        assert c.get("/api/roles", headers={"cookie": "uid=acct-x"}).json()["needs_resume"] is True
    assert len(calls) == 1


def test_an_edit_or_delete_made_on_another_instance_reaches_this_one(world):
    c = TestClient(api.app)
    h = {"cookie": "uid=acct-fe"}
    _put(c, _pdf(LINES))
    assert c.get("/api/roles", headers=h).json()["items"][0]["id"] in world["db"].ids["fe"]

    store = resumes.get_store()                                # another instance saves a correction...
    rec = store.get("acct-fe")
    rec["edits"] = {"skills": {"ml": ["PyTorch", "TensorFlow", "transformers", "LLM", "RAG", "pandas", "Python"]},
                    "headline": "Machine learning engineer", "summary": "Trains PyTorch models, builds LLM RAG",
                    "experience": [], "projects": []}
    store.put("acct-fe", rec)
    assert c.get("/api/roles", headers=h).json()["items"][0]["id"] in world["db"].ids["fe"]   # cached a while
    resumes._known.clear()                                     # ...and the few minutes pass
    assert c.get("/api/roles", headers=h).json()["items"][0]["id"] in world["db"].ids["ml"]

    store.delete("acct-fe")                                    # another instance deletes it
    resumes._known.clear()
    assert c.get("/api/roles", headers=h).json()["needs_resume"] is True


def test_a_profile_added_from_the_command_line_is_not_taken_for_a_deleted_upload(world):
    from jobhunter import profiles
    from tests.test_user_scoring import FRONTEND

    profiles.put("acct-cli", FRONTEND, source="cli")
    resumes._known.clear()
    c = TestClient(api.app)
    assert c.get("/api/roles", headers={"cookie": "uid=acct-cli"}).json().get("needs_resume") is not True
    assert profiles.candidate_for_account("acct-cli") is not None
