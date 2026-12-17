"""Each signed-in user's resume: the file, what was read from it, and what they corrected (issue #104).

    upload   bytes -> resume_file.extract (type from the bytes, scans and non-resumes refused, before any model)
                   -> resume.profile_from_text (one `cheap` :free call) -> resume_file.ground (nothing invented)
                   -> the file to Stratus, the record to the store; the previous file is deleted only after the new
                      one is saved
    patch    the user's corrections, kept apart from what was parsed: a re-parse never overwrites them
    delete   the file (removed from Stratus), the record, and their profile and scores in the database

Where a record lives follows the accounts (store.py): the Catalyst Data Store table ZonulyResumes on the deployed
instance — its database is a snapshot unpacked into /tmp at every start, so nothing written there survives a
restart — and data/accounts.db on a laptop. The `user_profile` / `user_score` rows (#103) are a cache rebuilt
from the record: `hydrate()` refills them on the user's first request after a restart.

Scores are computed where the profile is: right after an upload or a correction, and after a restart, a background
thread runs userscore.score_user for that one user (4-6 s on the public snapshot, the judge rubric off unless
config says otherwise). Nothing here logs resume text.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Any

from jobhunter import CONFIG, ROOT, resume_file
from jobhunter.accounts.store import CatalystStore, StoreError

log = logging.getLogger(__name__)

#: bumped when the parse changes enough that old profiles should be read again
PARSER_VERSION = "2026-12-17.1"
TABLE = os.environ.get("ZONULY_RESUMES_TABLE", "ZonulyResumes")
#: a Data Store text column is not unbounded: the record is stored compressed and refused past this
DATA_MAX = int(os.environ.get("ZONULY_RESUMES_DATA_MAX", "9500"))

_PU = (CONFIG.get("matching") or {}).get("per_user") or {}
#: judge-rubric calls per background scoring run (0 = the free lexical + selection scores only)
RUBRIC_AFTER_UPLOAD = int(_PU.get("rubric_after_upload", 0))
#: uploads per user: each costs a model call and a Stratus upload
UPLOADS_PER_HOUR = int(_PU.get("uploads_per_hour", 5))
UPLOADS_PER_DAY = int(_PU.get("uploads_per_day", 10))

#: what a user may correct, and the type each must have
EDITABLE: dict[str, type | tuple] = {
    "name": str, "headline": str, "summary": str, "years_experience": (int, float),
    "links": list, "education": list, "experience": list, "projects": list,
    "skills": dict, "strengths": list, "target_titles": list,
}
#: never kept: scoring does not need them, and a stored address or number is one more thing to protect
NOT_KEPT = ("email", "phone", "_resume_text", "_source")


class ResumeError(Exception):
    """A request we refuse, with the HTTP status and the sentence to show."""

    def __init__(self, status: int, message: str, code: str = "refused"):
        super().__init__(message)
        self.status, self.code = status, code


# ---------------------------------------------------------------- the record stores

def _pack(rec: dict) -> str:
    raw = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    out = "z:" + base64.b64encode(zlib.compress(raw, 9)).decode()
    if len(out) > DATA_MAX:
        raise ResumeError(422, "That resume is longer than we can store. Please upload a 1-2 page version.", "too_long")
    return out


def _unpack(data: str | None) -> dict | None:
    if not data:
        return None
    try:
        if data.startswith("z:"):
            return json.loads(zlib.decompress(base64.b64decode(data[2:])))
        return json.loads(data)
    except (ValueError, zlib.error):
        log.warning("resumes: a stored record could not be read")
        return None


class SqliteResumes:
    """data/accounts.db, beside the laptop's accounts (never jobhunter.db, which is published)."""

    name = "sqlite"

    def __init__(self, path: Path | None = None):
        self.path = Path(path or os.environ.get("ZONULY_ACCOUNTS_DB") or ROOT / "data" / "accounts.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.execute("create table if not exists resumes (user_uid text primary key, status text not null,"
                        " data text not null)")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def get(self, uid: str, request=None) -> dict | None:
        with self._connect() as con:
            row = con.execute("select data from resumes where user_uid = ?", (uid,)).fetchone()
        return _unpack(row[0]) if row else None

    def put(self, uid: str, rec: dict, request=None) -> None:
        data = _pack(rec)
        with self._lock, self._connect() as con:
            con.execute("insert into resumes (user_uid, status, data) values (?, 'ok', ?) "
                        "on conflict(user_uid) do update set data = excluded.data", (uid, data))

    def delete(self, uid: str, request=None) -> None:
        with self._lock, self._connect() as con:
            con.execute("delete from resumes where user_uid = ?", (uid,))


class CatalystResumes:
    """The Catalyst Data Store table ZonulyResumes (columns user_uid, status, data — create it in the console),
    reached with the admin credential the gateway puts on every request, like ZonulyUsers and ZonulyReports."""

    name = "catalyst"

    def __init__(self):
        self.c = CatalystStore()

    def _row(self, uid: str, request) -> dict | None:
        safe = str(uid).replace("'", "''")
        out = self.c._call(request, "POST", "/query", accept="application/vnd.catalyst.v2+zcql",
                           json={"query": f"SELECT * FROM {TABLE} WHERE user_uid = '{safe}'"})
        rows = [r.get(TABLE) or {} for r in (out.get("data") or [])]
        return rows[0] if rows else None

    def get(self, uid: str, request=None) -> dict | None:
        row = self._row(uid, request)
        return _unpack(row.get("data")) if row else None

    def put(self, uid: str, rec: dict, request=None) -> None:
        data = _pack(rec)
        row = self._row(uid, request)
        if row:
            self.c._call(request, "PATCH", f"/table/{TABLE}/row", json=[{"ROWID": row["ROWID"], "data": data}])
        else:
            self.c._call(request, "POST", f"/table/{TABLE}/row",
                         json=[{"user_uid": str(uid), "status": "ok", "data": data}])

    def delete(self, uid: str, request=None) -> None:
        row = self._row(uid, request)
        if row:
            self.c._call(request, "DELETE", f"/table/{TABLE}/row/{row['ROWID']}")


_store = None
_store_lock = threading.Lock()


def get_store():
    global _store
    with _store_lock:
        if _store is None:
            kind = os.environ.get("ZONULY_ACCOUNTS", "sqlite").strip().lower()
            _store = CatalystResumes() if kind == "catalyst" else SqliteResumes()
        return _store


def set_store(store) -> None:
    """For tests."""
    global _store, _known
    with _store_lock:
        _store = store
    _known = {}


def _blobs():
    from jobhunter.accounts import reports

    return reports.get_store()


# ---------------------------------------------------------------- the profile a record stands for

def effective(rec: dict) -> dict[str, Any]:
    """What the user's profile is: what was parsed, with every field they corrected laid over it."""
    return {**(rec.get("parsed") or {}), **(rec.get("edits") or {})}


def view(rec: dict | None, uid: str | None = None) -> dict[str, Any]:
    """The API answer: the file, the dates, the profile, which fields are the user's own, and the scoring state."""
    if not rec:
        return {"resume": None}
    from jobhunter import profiles

    prof = effective(rec)
    f = rec.get("file") or {}
    out = {"resume": {"name": f.get("name"), "size": f.get("size"), "kind": f.get("kind"),
                      "parsed_at": rec.get("parsed_at"), "updated_at": rec.get("updated_at")},
           "profile": prof, "parsed": rec.get("parsed") or {}, "edited": sorted((rec.get("edits") or {}).keys()),
           "incomplete": profiles.thin(prof), "not_found_in_file": rec.get("dropped") or 0}
    if uid is not None:
        cid = profiles.candidate_for_account(uid)
        out["scoring"] = "running" if cid in _running else "ready" if cid else "pending"
    return out


# ---------------------------------------------------------------- the database cache and scoring

_running: set[int] = set()
#: users whose profile changed while their run was going: that run goes round once more
_again: set[int] = set()
_run_lock = threading.Lock()
#: uid -> (checked at, has a record): a user with no resume costs one store lookup per few minutes, not per page;
#: one WITH a profile has it compared with the stored record as often, so an edit or a delete made on another
#: website instance reaches this one
_known: dict[str, tuple[float, bool]] = {}
_KNOWN_TTL = 300
#: a store that failed (the table not created yet, Catalyst down) is not asked again for this long
_FAIL_TTL = 60


def _score_soon(cid: int) -> None:
    """Score one user in the background: one run per user at a time, and a change that arrives during a run is
    scored by that run going round again (never dropped)."""
    from jobhunter import userscore

    with _run_lock:
        if cid in _running:
            _again.add(cid)
            return
        _running.add(cid)

    def run() -> None:
        while True:
            try:
                out = userscore.score_user(cid, rubric=RUBRIC_AFTER_UPLOAD)
                log.info("resumes: scored candidate %s: %s", cid,
                         {k: out.get(k) for k in ("pool", "gated", "selection", "skipped", "seconds")})
            except Exception as e:  # noqa: BLE001 — a failed run leaves "pending"; the next change or restart retries
                log.error("resumes: scoring candidate %s failed: %s", cid, type(e).__name__)
            with _run_lock:
                if cid in _again:
                    _again.discard(cid)
                    continue
                _running.discard(cid)
                return

    if os.environ.get("ZONULY_RESUME_SCORE_INLINE"):       # tests: deterministic, no thread
        run()
    else:
        threading.Thread(target=run, name=f"userscore-{cid}", daemon=True).start()


def activate(uid: str, rec: dict) -> int:
    """Put the record's profile into the database (#103's user_profile) and score it. Returns the candidate id."""
    from jobhunter import profiles

    cid = profiles.put(uid, effective(rec), source=f"resume:{rec.get('extractor') or 'upload'}")
    _known[uid] = (time.time(), True)
    _score_soon(cid)
    return cid


def hydrate(uid: str, request=None) -> int | None:
    """The user's candidate id, refilled from their stored record when the database lost it (a restart, a new
    snapshot) and brought up to date when the record changed elsewhere (another instance). None when they have no
    resume. The store is asked at most once per few minutes per user; a failing store, once a minute."""
    from jobhunter import profiles

    cid = profiles.candidate_for_account(uid)
    seen = _known.get(uid)
    fresh = seen and time.time() - seen[0] < (_KNOWN_TTL if seen[1] is not None else _FAIL_TTL)
    if fresh and not (seen[1] is True and cid is None):      # a known record whose local copy vanished: refill it
        return cid
    try:
        rec = get_store().get(uid, request=request)
    except StoreError as e:
        log.warning("resumes: store unreachable while loading a profile: %s", str(e)[:200])
        _known[uid] = (time.time(), None)            # None = unknown: asked again after _FAIL_TTL
        return cid
    _known[uid] = (time.time(), rec is not None)
    if rec is None:
        if cid is not None and str(profiles.source_of(uid) or "").startswith("resume:"):
            profiles.remove(uid)                     # an upload deleted on another instance
            return None
        return cid                                   # a profile put in another way (run.py users add-profile)
    if cid is not None and profiles.profile_hash(effective(rec)) == _local_hash(cid):
        return cid
    return activate(uid, rec)


def _local_hash(cid: int) -> str | None:
    from jobhunter import profiles

    p = profiles.get(cid)
    return profiles.profile_hash(p) if p else None


def running(cid: int | None) -> bool:
    return cid is not None and cid in _running


# ---------------------------------------------------------------- what the routes call

_uploads: dict[str, list[float]] = {}


def _rate(uid: str) -> None:
    now = time.time()
    recent = [t for t in _uploads.get(uid, []) if now - t < 86400]
    if len([t for t in recent if now - t < 3600]) >= UPLOADS_PER_HOUR or len(recent) >= UPLOADS_PER_DAY:
        _uploads[uid] = recent
        raise ResumeError(429, "You've uploaded several resumes in a short time. Please try again later.", "rate")
    _uploads[uid] = [*recent, now]


def _clean_name(name: str | None, kind: str) -> str:
    base = os.path.basename(str(name or "")).strip()[:120] or "resume"
    return "".join(ch for ch in base if ch.isprintable()) or f"resume.{kind}"


def upload(uid: str, filename: str | None, data: bytes, request=None) -> dict[str, Any]:
    """Read, check, parse, store and score one uploaded resume. Raises ResumeError."""
    from jobhunter import resume

    if not uid or uid in ("local", "internal"):
        raise ResumeError(401, "Sign in to upload your resume.", "signed_out")
    try:
        info = resume_file.extract(data)
    except resume_file.ResumeFileError as e:
        raise ResumeError(422, str(e), e.code) from None
    _rate(uid)
    store, blobs = get_store(), _blobs()
    try:
        old = store.get(uid, request=request)       # before the model: a store that is down costs no model call
    except StoreError as e:
        log.error("resumes: the record store failed before an upload: %s", str(e)[:300])
        raise ResumeError(503, "Your resume can't be saved right now, please try again in a minute.", "store") from e
    parsed = resume.profile_from_text(_private_out(info["text"]), purpose="resume-upload")
    if parsed is None:
        raise ResumeError(503, "We couldn't read your resume right now. Please try again in a few minutes.",
                          "model_unavailable")
    parsed, dropped = resume_file.ground(parsed, info["text"])
    for k in NOT_KEPT:
        parsed.pop(k, None)
    why = resume_file.usable(parsed)
    if why:
        raise ResumeError(422, why, "not_resume")

    try:
        key = blobs.put_file(data, info["mime"], request=request)
    except StoreError as e:
        log.error("resumes: storing an upload failed: %s", str(e)[:300])
        raise ResumeError(503, "Your resume can't be saved right now, please try again in a minute.", "store") from e
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    rec = {"parsed": parsed, "edits": (old or {}).get("edits") or {},
           "file": {"key": key, "name": _clean_name(filename, info["kind"]), "size": len(data), "kind": info["kind"]},
           "parsed_at": now, "updated_at": now, "parser": PARSER_VERSION, "extractor": info["extractor"],
           "dropped": len(dropped)}
    try:
        store.put(uid, rec, request=request)
    except ResumeError:
        _forget(blobs, key, request)
        raise
    except StoreError as e:
        _forget(blobs, key, request)
        log.error("resumes: saving the record failed: %s", str(e)[:300])
        raise ResumeError(503, "Your resume can't be saved right now, please try again in a minute.", "store") from e
    old_key = ((old or {}).get("file") or {}).get("key")
    if old_key and old_key != key:
        _forget(blobs, old_key, request)               # the new one is saved: now the old file may go
    activate(uid, rec)
    log.info("resumes: parsed an upload (%s, %d chars, %d names not in the text dropped)",
             info["extractor"], info["chars"], len(dropped))
    return view(rec, uid)


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w/])\+?\d[\d ().-]{7,}\d(?![\w/])")


def _private_out(text: str) -> str:
    """The text the model reads, without the email address and phone number: they are not kept anyway, and a
    :free model's provider may keep what it is sent."""
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))


def _forget(blobs, key: str, request) -> None:
    try:
        blobs.delete_file(key, request=request)
    except StoreError as e:
        log.warning("resumes: an old file was not deleted: %s", str(e)[:200])


def get(uid: str, request=None) -> dict[str, Any]:
    try:
        rec = get_store().get(uid, request=request)
    except StoreError as e:
        raise ResumeError(503, "Your resume can't be reached right now, please try again in a minute.", "store") from e
    return view(rec, uid)


#: the entries a user may correct: (text fields, list-of-text fields)
_ROWS = {"experience": ({"title", "company", "dates"}, {"highlights"}),
         "education": ({"degree", "institution", "years", "grade"}, set()),
         "projects": ({"name", "description", "url"}, {"tech"})}


def _valid(field: str, value: Any) -> Any:
    want = EDITABLE.get(field)
    if want is None:
        raise ResumeError(422, f"{field} can't be edited.", "field")
    if value is None:
        return None
    if not isinstance(value, want) or isinstance(value, bool):
        raise ResumeError(422, f"{field} has the wrong shape.", "field")
    if field == "skills":
        if not all(isinstance(k, str) and isinstance(v, list) and all(isinstance(s, str) for s in v)
                   for k, v in value.items()):
            raise ResumeError(422, "skills must be lists of words.", "field")
        value = {k[:40]: [s.strip()[:60] for s in v if s.strip()][:80] for k, v in list(value.items())[:12]}
    elif isinstance(value, str):
        value = value.strip()[:2000]
    elif field in _ROWS:
        keys, lists = _ROWS[field]
        if not all(isinstance(r, dict) for r in value):
            raise ResumeError(422, f"{field} must be a list of entries.", "field")
        rows = []
        for r in value[:40]:
            row = {}
            for k, v in r.items():
                if k in keys and (v is None or isinstance(v, str)):
                    row[k] = v.strip()[:500] if isinstance(v, str) else None
                elif k in lists and isinstance(v, list) and all(isinstance(x, str) for x in v):
                    row[k] = [x.strip()[:500] for x in v if x.strip()][:20]
                else:
                    raise ResumeError(422, f"{field} has an entry with an unexpected {k}.", "field")
            if any(row.values()):
                rows.append(row)
        value = rows
    elif isinstance(value, list):
        if not all(isinstance(x, str) for x in value):
            raise ResumeError(422, f"{field} must be a list of words or lines.", "field")
        value = [x.strip()[:300] for x in value if x.strip()][:40]
    if len(json.dumps(value, default=str)) > 20_000:
        raise ResumeError(422, f"{field} is too long.", "field")
    return value


def patch(uid: str, fields: dict[str, Any], request=None) -> dict[str, Any]:
    """Save the user's corrections. A field set to null goes back to what was parsed."""
    if not isinstance(fields, dict) or not fields:
        raise ResumeError(422, "Nothing to save.", "empty")
    clean = {k: _valid(k, v) for k, v in fields.items()}
    try:
        rec = get_store().get(uid, request=request)
    except StoreError as e:
        raise ResumeError(503, "Your resume can't be reached right now, please try again in a minute.", "store") from e
    if not rec:
        raise ResumeError(404, "Upload your resume first.", "no_resume")
    edits = dict(rec.get("edits") or {})
    for k, v in clean.items():
        if v is None:
            edits.pop(k, None)
        else:
            edits[k] = v
    rec["edits"] = edits
    rec["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        get_store().put(uid, rec, request=request)
    except StoreError as e:
        raise ResumeError(503, "Your changes can't be saved right now, please try again in a minute.", "store") from e
    activate(uid, rec)
    return view(rec, uid)


def delete(uid: str, request=None) -> dict[str, Any]:
    """Remove the file from storage, the record, and the profile and scores in the database."""
    from jobhunter import profiles

    store = get_store()
    try:
        rec = store.get(uid, request=request)
        key = ((rec or {}).get("file") or {}).get("key")
        if key:
            _blobs().delete_file(key, request=request)
        store.delete(uid, request=request)
    except StoreError as e:
        log.error("resumes: delete failed: %s", str(e)[:300])
        raise ResumeError(503, "Your resume can't be removed right now, please try again in a minute.", "store") from e
    profiles.remove(uid)
    _known[uid] = (time.time(), False)
    return {"resume": None, "deleted": True}
