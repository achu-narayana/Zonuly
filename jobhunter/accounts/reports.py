"""Problem reports: a signed-in user tells ZoNuLy something is wrong (2026-12-12, his ask: "if he sees any problem, he
has to notify ZoNuLy … he takes a screenshot of it … he will describe the problem … once it has been seen by the team,
we will keep the status as 'we are working on it'. Once it is done, we will send a message: 'The issue has been
resolved'").

His choices: signed-in users only (name and email come from the account); a floating "Report a problem" button on every
page; kinds Problem · Suggestion · Other; screenshots in Catalyst Stratus (moved from File Store on 2026-12-12, his
"shift that to Stratus so that we don't take a risk": File Store reached its end of life on 2026-10-31); mail from
no-reply@tejmul.in; the admin is told of each new report by email and works them
on an admin page; the user is emailed once, when the report is resolved.

Where reports live, like accounts (store.py): the deployed database is a snapshot replaced on every deploy, so on
AppSail (ZONULY_ACCOUNTS=catalyst) a report is a row of the Catalyst Data Store table ZonulyReports — three columns,
`user_email`, `status` and `data` (Text, the rest as JSON) — and its screenshots (and profile pictures) are objects in
the Stratus bucket ZONULY_STRATUS_BUCKET (default zonuly-reports). Screenshots stored before the move have numeric ids
and are still read from the File Store folder ZonulyReports. On a laptop: data/accounts.db and data/reports/.

Stratus is free for 1,000 uploads a month; past that Catalyst bills (a $5 minimum), and the budget is $0. So every
upload is counted on a meter row in the same table (status "meter", user_email "meter:stratus:YYYY-MM") and refused at
STRATUS_MONTHLY_UPLOADS (900). A refused upload loses nothing: the report is kept and its screenshots reach the admins
attached to the email, as they always do.

The admins are ZONULY_ADMIN_EMAILS (comma-separated; a GitHub secret, never in this public repo). On a laptop there is
one user and nothing to decide: the local API is its admin.

Status: new → working ("We're working on it") → resolved. Moving to resolved mails the user once (emailed_at); if that
mail fails the admin page says so and resolving again retries it.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote

import httpx

from jobhunter import ROOT, access, secret
from jobhunter.accounts.store import CatalystStore, StoreError, _header

log = logging.getLogger(__name__)

KINDS = {"problem": "Problem", "suggestion": "Suggestion", "other": "Other"}
STATUSES = ("new", "working", "resolved")
STATUS_TEXT = {"new": "Received", "working": "We're working on it", "resolved": "Resolved"}
MAX_TEXT = 2000
MAX_NAME = 80
MAX_IMAGES = 3
#: after the browser has shrunk it (components/problem-box.tsx: 1600 px, JPEG): a screenshot is ~100–400 KB
MAX_IMAGE_BYTES = 1_500_000
#: per account, per hour
RATE_PER_HOUR = 5
TABLE = os.environ.get("ZONULY_REPORTS_TABLE", "ZonulyReports")
FOLDER = os.environ.get("ZONULY_REPORTS_FOLDER", "ZonulyReports")      # File Store: read-only, for the old screenshots
BUCKET = os.environ.get("ZONULY_STRATUS_BUCKET", "zonuly-reports")
#: under the 1,000 free uploads a month (Catalyst Stratus pricing): the meter refuses the rest, nothing can bill
STRATUS_MONTHLY_UPLOADS = 900
METER = "meter"
LOCAL_USER = {"email": "local@zonuly", "uid": "local"}

_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF8", "image/gif"))
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
_KEY = re.compile(r"[0-9a-f]{32}\.(png|jpg|gif|webp)")
#: 2026-12-17 (#104): resume files, under their own prefix in the same bucket, behind the same monthly meter
_DOC_EXT = {"application/pdf": "pdf", "text/plain": "txt",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}
_DOC_KEY = re.compile(r"resumes/[0-9a-f]{32}\.(pdf|docx|txt)")
#: the Stratus host for each Catalyst data centre (docs: Upload Object), keyed by the API domain's ending
_STRATUS_DC = ((".zoho.in", ".zohostratus.in"), (".zoho.eu", ".zohostratus.eu"), (".zoho.com.au", ".zohostratus.com.au"),
               (".zohocloud.ca", ".zohostratus.ca"), (".zoho.sa", ".zohostratus.sa"), (".zoho.jp", ".zohostratus.jp"),
               (".zoho.com", ".zohostratus.com"))


class ReportError(ValueError):
    """The report cannot be accepted as sent (shown to the user)."""


def site() -> str:
    return (secret("ZONULY_PUBLIC_URL") or "https://zonuly.tejmul.in").rstrip("/")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ------------------------------------------------------------------ who

def admins() -> set[str]:
    return {e.strip().lower() for e in secret("ZONULY_ADMIN_EMAILS").split(",") if e.strip()}


def viewer(headers) -> dict | None:
    """The signed-in user ({uid, email}); on a laptop with no sign-in, the one local user; else None."""
    s = access.session_user(headers)
    if s and s.get("uid") != "internal" and s.get("email"):
        return {"uid": str(s["uid"]), "email": str(s["email"]).lower()}
    return dict(LOCAL_USER) if not access.PUBLIC else None


def is_admin(user: dict | None) -> bool:
    if user is None:
        return False
    return not access.PUBLIC or user["email"].lower() in admins()


# ------------------------------------------------------------------ checking what was sent

def clean_name(raw) -> str | None:
    name = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    name = re.sub(r"\s{2,}", " ", name)
    if not name:
        return None
    if len(name) > MAX_NAME:
        raise ReportError(f"A name is at most {MAX_NAME} characters.")
    return name


def image_bytes(item: str) -> tuple[bytes, str]:
    """A data URL (or bare base64) → (bytes, mime). The type is read from the bytes, never from what was claimed."""
    b64 = item.split(",", 1)[1] if item.startswith("data:") else item
    if len(b64) > MAX_IMAGE_BYTES * 4 // 3 + 8:
        raise ReportError("A screenshot is too large (at most 1.5 MB after shrinking).")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ReportError("A screenshot could not be read.") from e
    if len(data) > MAX_IMAGE_BYTES:
        raise ReportError("A screenshot is too large (at most 1.5 MB after shrinking).")
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return data, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    raise ReportError("Screenshots must be PNG, JPEG, GIF or WebP images.")


def check(kind, message, page, images) -> tuple[str, str, str | None, list[tuple[bytes, str]]]:
    kind = str(kind or "problem").lower()
    if kind not in KINDS:
        raise ReportError("Pick Problem, Suggestion or Other.")
    message = re.sub(r"\r\n?", "\n", str(message or "")).strip()
    if len(message) < 3:
        raise ReportError("Tell us in a few words what happened.")
    if len(message) > MAX_TEXT:
        raise ReportError(f"Please keep it under {MAX_TEXT} characters.")
    page = str(page or "").strip()[:300] or None
    if page and not page.startswith("/"):
        page = None
    images = list(images or [])
    if len(images) > MAX_IMAGES:
        raise ReportError(f"At most {MAX_IMAGES} screenshots.")
    return kind, message, page, [image_bytes(str(i)) for i in images]


_rate: dict[str, list[float]] = {}
_rate_lock = threading.Lock()


def _rate_ok(email: str) -> bool:
    now = time.time()
    with _rate_lock:
        recent = [t for t in _rate.get(email, []) if now - t < 3600]
        if len(recent) >= RATE_PER_HOUR:
            _rate[email] = recent
            return False
        _rate[email] = [*recent, now]
        return True


# ------------------------------------------------------------------ the two stores

class SqliteReports:
    """data/accounts.db (beside the laptop's accounts, never in jobhunter.db, which is published) + data/reports/."""

    name = "sqlite"

    def __init__(self, path: Path | None = None, files: Path | None = None):
        self.path = Path(path or os.environ.get("ZONULY_ACCOUNTS_DB") or ROOT / "data" / "accounts.db")
        self.files = Path(files or self.path.parent / "reports")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.execute("create table if not exists reports (id integer primary key autoincrement,"
                        " user_email text not null, status text not null, data text not null)")

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    @staticmethod
    def _rec(row) -> dict:
        return {**json.loads(row["data"]), "id": str(row["id"]), "email": row["user_email"], "status": row["status"]}

    def insert(self, rec: dict, request=None) -> str:
        with self._lock, self._connect() as con:
            cur = con.execute("insert into reports (user_email, status, data) values (?, ?, ?)",
                              (rec["email"], rec["status"], json.dumps(_data(rec))))
            return str(cur.lastrowid)

    def update(self, rec: dict, request=None) -> None:
        with self._lock, self._connect() as con:
            con.execute("update reports set status = ?, data = ? where id = ?",
                        (rec["status"], json.dumps(_data(rec)), int(rec["id"])))

    def get(self, rid: str, request=None) -> dict | None:
        if not str(rid).isdigit():
            return None
        with self._connect() as con:
            row = con.execute("select * from reports where id = ?", (int(rid),)).fetchone()
        return self._rec(row) if row else None

    def list(self, email: str | None = None, request=None) -> list[dict]:
        with self._connect() as con:
            rows = (con.execute("select * from reports where user_email = ? order by id desc limit 200", (email,))
                    if email else con.execute("select * from reports order by id desc limit 300")).fetchall()
        return [self._rec(r) for r in rows]

    def put_image(self, data: bytes, mime: str, request=None) -> str:
        fid = f"{uuid.uuid4().hex}.{_EXT[mime]}"
        self.files.mkdir(parents=True, exist_ok=True)
        (self.files / fid).write_bytes(data)
        return fid

    def read_image(self, fid: str, request=None) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{32}\.(png|jpg|gif|webp)", fid):
            raise StoreError("no such screenshot")
        return (self.files / fid).read_bytes()

    # ---- documents (resumes, #104): data/reports/resumes/

    def put_file(self, data: bytes, mime: str, request=None) -> str:
        key = f"resumes/{uuid.uuid4().hex}.{_DOC_EXT[mime]}"
        (self.files / "resumes").mkdir(parents=True, exist_ok=True)
        (self.files / key).write_bytes(data)
        return key

    def read_file(self, key: str, request=None) -> bytes:
        if not _DOC_KEY.fullmatch(str(key)):
            raise StoreError("no such file")
        return (self.files / key).read_bytes()

    def delete_file(self, key: str, request=None) -> None:
        if not _DOC_KEY.fullmatch(str(key)):
            raise StoreError("no such file")
        (self.files / key).unlink(missing_ok=True)


class CatalystReports:
    """The Catalyst Data Store table ZonulyReports + the Stratus bucket for screenshots and profile pictures, reached
    with the admin credential the Catalyst gateway puts on every request (the same way as accounts,
    store.CatalystStore). Stratus is called the way Catalyst's own Python SDK calls it as admin
    (zcatalyst_sdk/stratus: AuthUtil + Bucket.put_object/get_object): POST /bucket/signature gives a signed policy,
    then PUT / GET https://{bucket}[-development].zohostratus.in/_signed/{key} with it as query parameters."""

    name = "catalyst"

    def __init__(self):
        self.c = CatalystStore()
        self._folder: str | None = FOLDER if FOLDER.isdigit() else None
        self._sign: tuple[float, dict] | None = None        # (good until, epoch s; the query parameters)

    def _q(self, request, query: str) -> list[dict]:
        out = self.c._call(request, "POST", "/query", accept="application/vnd.catalyst.v2+zcql", json={"query": query})
        return [r.get(TABLE) or {} for r in (out.get("data") or [])]

    @staticmethod
    def _rec(row: dict) -> dict:
        try:
            data = json.loads(row.get("data") or "{}")
        except ValueError:
            data = {}
        return {**data, "id": str(row["ROWID"]), "email": row.get("user_email"), "status": row.get("status") or "new",
                "created_at": data.get("created_at") or row.get("CREATEDTIME")}

    def insert(self, rec: dict, request=None) -> str:
        out = self.c._call(request, "POST", f"/table/{TABLE}/row",
                           json=[{"user_email": rec["email"], "status": rec["status"], "data": json.dumps(_data(rec))}])
        return str((out.get("data") or [{}])[0]["ROWID"])

    def update(self, rec: dict, request=None) -> None:
        self.c._call(request, "PATCH", f"/table/{TABLE}/row",
                     json=[{"ROWID": rec["id"], "status": rec["status"], "data": json.dumps(_data(rec))}])

    def get(self, rid: str, request=None) -> dict | None:
        if not str(rid).isdigit():
            return None
        rows = self._q(request, f"SELECT * FROM {TABLE} WHERE ROWID = {int(rid)}")
        rows = [r for r in rows if r.get("status") != METER]
        return self._rec(rows[0]) if rows else None

    def list(self, email: str | None = None, request=None) -> list[dict]:
        if email:
            safe = email.replace("'", "''")
            q = f"SELECT * FROM {TABLE} WHERE user_email = '{safe}' ORDER BY CREATEDTIME DESC LIMIT 200"
        else:
            q = f"SELECT * FROM {TABLE} ORDER BY CREATEDTIME DESC LIMIT 300"       # the meter rows are dropped below
        return [self._rec(r) for r in self._q(request, q) if r.get("status") != METER]

    # ---- Stratus

    def _bucket_url(self, request) -> str:
        """https://{bucket}[-development].zohostratus.{dc} — the environment from the gateway's header, the data centre
        from the API domain (X_ZOHO_STRATUS_RESOURCE_SUFFIX, which the SDK reads, wins when AppSail sets it)."""
        suffix = os.environ.get("X_ZOHO_STRATUS_RESOURCE_SUFFIX")
        if not suffix:
            host = self.c.base.split("://", 1)[-1].split("/", 1)[0]
            suffix = next((s for end, s in _STRATUS_DC if host.endswith(end)), ".zohostratus.in")
        env = (_header(request.headers, "X-ZC-Environment") if request is not None else None) or "Development"
        return f"https://{BUCKET}{'-development' if env == 'Development' else ''}{suffix}"

    def _signature(self, request) -> dict:
        """The bucket's signed policy (stsPolicy, stsSignature), kept until five minutes before it expires."""
        if self._sign and self._sign[0] > time.time():
            return self._sign[1]
        out = self.c._call(request, "POST", "/bucket/signature", params={"bucket_name": BUCKET})
        d = out.get("data") or {}
        if not d.get("signature"):
            raise StoreError(f"Stratus gave no signature for bucket {BUCKET} — is it created in the console?")
        params = {k: v[0] for k, v in parse_qs(d["signature"]).items()}
        until = int(d.get("expiry_time") or 0) / 1000 - 300
        self._sign = (until, params)
        return params

    def _object(self, request, method: str, key: str, **kwargs) -> httpx.Response:
        url = f"{self._bucket_url(request)}/_signed/{quote(key)}"
        try:
            r = httpx.request(method, url, params=self._signature(request), timeout=20, **kwargs)
        except httpx.HTTPError as e:
            raise StoreError(f"Stratus unreachable: {e}") from e
        if r.status_code >= 400:
            if r.status_code in (401, 403):
                self._sign = None                           # a stale signature: the next call asks for a new one
            raise StoreError(f"Stratus {method} {key} -> HTTP {r.status_code}: {r.text[:300]}")
        return r

    def _meter(self, request) -> None:
        """Count one upload this month; refuse past STRATUS_MONTHLY_UPLOADS so the free tier is never passed."""
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        tag = f"meter:stratus:{month}"
        rows = self._q(request, f"SELECT * FROM {TABLE} WHERE user_email = '{tag}'")
        if not rows:
            self.c._call(request, "POST", f"/table/{TABLE}/row",
                         json=[{"user_email": tag, "status": METER, "data": json.dumps({"uploads": 1})}])
            return
        row = rows[0]
        try:
            used = int(json.loads(row.get("data") or "{}").get("uploads") or 0)
        except (ValueError, AttributeError):
            used = 0
        if used >= STRATUS_MONTHLY_UPLOADS:
            raise StoreError(f"Stratus: {used} uploads this month, the free-tier guard is {STRATUS_MONTHLY_UPLOADS}")
        self.c._call(request, "PATCH", f"/table/{TABLE}/row",
                     json=[{"ROWID": row["ROWID"], "data": json.dumps({"uploads": used + 1})}])

    def put_image(self, data: bytes, mime: str, request=None) -> str:
        key = f"{uuid.uuid4().hex}.{_EXT[mime]}"
        self._meter(request)
        self._object(request, "PUT", key, content=data,
                     headers={"Content-Type": mime, "compress": "false", "overwrite": "false"})
        return key

    def read_image(self, fid: str, request=None) -> bytes:
        fid = str(fid)
        if _KEY.fullmatch(fid):
            return self._object(request, "GET", fid).content
        if fid.isdigit():                                   # stored in File Store before 2026-12-12
            return self.c._call(request, "GET", f"/folder/{self.folder(request)}/file/{fid}/download", raw=True).content
        raise StoreError("no such screenshot")

    # ---- documents (resumes, #104): the same bucket, under resumes/, counted on the same meter

    def put_file(self, data: bytes, mime: str, request=None) -> str:
        key = f"resumes/{uuid.uuid4().hex}.{_DOC_EXT[mime]}"
        self._meter(request)
        self._object(request, "PUT", key, content=data,
                     headers={"Content-Type": mime, "compress": "false", "overwrite": "false"})
        return key

    def read_file(self, key: str, request=None) -> bytes:
        if not _DOC_KEY.fullmatch(str(key)):
            raise StoreError("no such file")
        return self._object(request, "GET", key).content

    def delete_file(self, key: str, request=None) -> None:
        """Remove the object for good — the admin route the Catalyst SDK uses (zcatalyst_sdk stratus
        Bucket.delete_objects: PUT /bucket/object?bucket_name=…, {"objects": [{"key": …}]})."""
        if not _DOC_KEY.fullmatch(str(key)):
            raise StoreError("no such file")
        self.c._call(request, "PUT", "/bucket/object", params={"bucket_name": BUCKET},
                     json={"objects": [{"key": key}]})

    def folder(self, request) -> str:
        """The old File Store folder's id (read-only now)."""
        if self._folder is None:
            out = self.c._call(request, "GET", "/folder")
            for f in out.get("data") or []:
                if str(f.get("folder_name", "")).lower() == FOLDER.lower():
                    self._folder = str(f["id"])
                    break
            else:
                raise StoreError(f"no File Store folder named {FOLDER}")
        return self._folder


def _data(rec: dict) -> dict:
    """What goes in the `data` column: everything but the id and the two columns of their own."""
    return {k: v for k, v in rec.items() if k not in ("id", "email", "status")}


_store = None
_store_lock = threading.Lock()


def get_store():
    global _store
    with _store_lock:
        if _store is None:
            kind = os.environ.get("ZONULY_ACCOUNTS", "sqlite").strip().lower()
            _store = CatalystReports() if kind == "catalyst" else SqliteReports()
        return _store


def set_store(store) -> None:
    """For tests."""
    global _store
    with _store_lock:
        _store = store


# ------------------------------------------------------------------ what each side sees

def for_user(rec: dict) -> dict:
    return {"id": rec["id"], "kind": rec.get("kind"), "kind_label": KINDS.get(rec.get("kind") or "", "Other"),
            "message": rec.get("message"), "page": rec.get("page"), "status": rec["status"],
            "status_text": STATUS_TEXT.get(rec["status"], rec["status"]), "created_at": rec.get("created_at"),
            "resolved_at": rec.get("resolved_at"), "note": rec.get("note"), "images": len(rec.get("files") or [])}


def for_admin(rec: dict) -> dict:
    return for_user(rec) | {"email": rec.get("email"), "name": rec.get("name"), "user_agent": rec.get("user_agent"),
                            "working_at": rec.get("working_at"), "emailed_at": rec.get("emailed_at"),
                            "mail_error": rec.get("mail_error"), "admin_mailed": rec.get("admin_mailed"),
                            "screenshots_emailed": rec.get("screenshots_emailed") or 0}


# ------------------------------------------------------------------ the mail

def _first(name: str | None, email: str) -> str:
    return (name or "").split(" ")[0] or "there"


def _page(body: str) -> str:
    return ("<div style=\"font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.55;"
            f"color:#111;max-width:560px\">{body}<p style=\"color:#888;font-size:12px;margin-top:28px\">— ZoNuLy · "
            f"<a href=\"{site()}\" style=\"color:#888\">{site().split('//')[-1]}</a></p></div>")


def _quote(text: str) -> str:
    return ("<blockquote style=\"margin:12px 0;padding:8px 12px;border-left:3px solid #ddd;color:#444\">"
            + html.escape(text).replace("\n", "<br>") + "</blockquote>")


def admin_mail(rec: dict) -> tuple[str, str, str]:
    kind = KINDS.get(rec.get("kind") or "", "Report")
    first_line = (rec.get("message") or "").split("\n")[0][:60]
    who = f"{rec['name']} <{rec['email']}>" if rec.get("name") else rec["email"]
    link = f"{site()}/admin/reports#r{rec['id']}"
    subject = f"[ZoNuLy] {kind} #{rec['id']}: {first_line}"
    shots = len(rec.get("files") or []) or rec.get("screenshots_emailed") or 0
    # 2026-12-12: no Reply-To. Answering this email would write to the user from the admin's own inbox; the user hears
    # back from no-reply@tejmul.in when the report is marked resolved. The button opens the report on the admin page,
    # where one click resolves it and sends that email — a link that changed state by itself would be clicked by mail
    # scanners.
    text = (f"{kind} from {who}\nPage: {rec.get('page') or '—'}\nScreenshots (attached): {shots}\n\n"
            f"{rec.get('message')}\n\nMark resolved: {link}\n(opens the report; Resolved there emails the user from "
            "ZoNuLy, not from you)\n")
    body = (f"<p><b>{html.escape(kind)}</b> from {html.escape(who)}<br>Page: {html.escape(rec.get('page') or '—')}"
            f"<br>Screenshots (attached): {shots}</p>{_quote(rec.get('message') or '')}"
            f"<p><a href=\"{link}\" style=\"display:inline-block;padding:9px 16px;background:#111;color:#fff;"
            "text-decoration:none;border-radius:6px;font-weight:600\">Mark resolved</a></p>"
            "<p style=\"color:#666;font-size:12px\">Opens the report on the admin page. Resolved there emails the user "
            "from ZoNuLy, not from you; replying to this email reaches no one.</p>")
    return subject, text, _page(body)


def resolved_mail(rec: dict) -> tuple[str, str, str]:
    hi = _first(rec.get("name"), rec["email"])
    note = (rec.get("note") or "").strip()
    subject = "Your ZoNuLy report has been resolved"
    text = (f"Hi {hi},\n\nThanks for telling us about this. The issue you reported has been resolved.\n\n"
            + (f"{note}\n\n" if note else "")
            + "What you wrote:\n" + "\n".join(f"> {line}" for line in (rec.get("message") or "").split("\n"))
            + f"\n\nIf anything else looks wrong, the Report a problem button is on every page.\n\n— ZoNuLy · {site()}\n")
    body = (f"<p>Hi {html.escape(hi)},</p><p>Thanks for telling us about this. The issue you reported has been "
            "resolved.</p>" + (f"<p>{html.escape(note).replace(chr(10), '<br>')}</p>" if note else "")
            + "<p style=\"color:#666;margin-bottom:0\">What you wrote:</p>" + _quote(rec.get("message") or "")
            + "<p>If anything else looks wrong, the <b>Report a problem</b> button is on every page.</p>")
    return subject, text, _page(body)


def _send(to: str, parts: tuple[str, str, str], request, **kw) -> None:
    from jobhunter.accounts import mail

    mail.send_message(to, *parts, request=request, **kw)


# ------------------------------------------------------------------ the flow

def create(user: dict, body: dict, request=None, user_agent: str | None = None) -> dict:
    """A new report from a signed-in user: checked, screenshots stored, the row written, the admins told by email
    (a failed note never loses the report)."""
    from jobhunter.accounts import store as accounts

    kind, message, page, images = check(body.get("kind"), body.get("message"), body.get("page"), body.get("images"))
    name = clean_name(body.get("name"))
    if not _rate_ok(user["email"]):
        raise ReportError("That's a lot of reports in an hour — please try again a little later.")
    profile = None
    if user["email"] != LOCAL_USER["email"]:
        try:
            profile = accounts.get_store().get_user(user["email"], request=request)
            if name and profile is not None and not profile.get("name"):       # the box asks once; kept on the profile
                profile = accounts.get_store().set_name(user["email"], name, request=request)
        except StoreError as e:
            log.warning("reports: profile not read: %s", e)
    st = get_store()
    rec = {"email": user["email"], "name": (profile or {}).get("name") or name, "kind": kind, "message": message,
           "page": page, "status": "new", "files": [], "created_at": _now(),
           "user_agent": (user_agent or "")[:200] or None}
    try:
        rec["files"] = [{"id": st.put_image(data, mime, request=request), "mime": mime} for data, mime in images]
    except StoreError as e:
        # Stratus refused (the bucket missing, the free-tier meter full, a network fault). The report is kept without
        # stored screenshots; they reach the admins attached to the new-report email either way.
        log.warning("reports: screenshots not stored (%s); they go by email", e)
        rec["files"], rec["screenshots_emailed"] = [], len(images)
    try:
        rec["id"] = st.insert(rec, request=request)
    except StoreError as e:
        # 2026-12-12: the Data Store table was not there yet and a user saw Catalyst's error. A report is never lost:
        # it goes to the admins by email with its screenshots, and the user is thanked as usual.
        log.warning("reports: not stored (%s); sent to the admins by email instead", e)
        return _by_email(rec, images, request)
    sent = []
    for to in sorted(admins()):
        try:
            _send(to, admin_mail(rec), request, attachments=_attachments(images))
            sent.append(to)
        except Exception as e:  # noqa: BLE001 — the report is kept; the admin page shows it anyway
            log.warning("reports: admin note for #%s not sent: %s", rec["id"], e)
    if sent:
        rec["admin_mailed"] = True
        try:
            st.update(rec, request=request)
        except StoreError as e:
            log.warning("reports: admin_mailed not recorded: %s", e)
    log.info("reports: #%s %s from %s, %d screenshot(s)", rec["id"], kind, user["email"], len(rec["files"]))
    return for_user(rec)


def _attachments(images: list[tuple[bytes, str]]) -> list[tuple[bytes, str, str]]:
    """The screenshots as email attachments: the admin always has them, whatever the file store does."""
    return [(data, mime, f"screenshot-{i + 1}.{_EXT[mime]}") for i, (data, mime) in enumerate(images)]


def _by_email(rec: dict, images: list[tuple[bytes, str]], request) -> dict:
    """The store could not keep the report: the admins get all of it by email, screenshots attached. Raises StoreError
    only when no admin could be mailed either (the route then says, plainly, to try again)."""
    kind = KINDS.get(rec.get("kind") or "", "Report")
    who = f"{rec['name']} <{rec['email']}>" if rec.get("name") else rec["email"]
    first_line = (rec.get("message") or "").split("\n")[0][:60]
    why = ("Not saved to the Data Store (is the ZonulyReports table there?), so it came by email and is not on the "
           "Reports page.")
    subject = f"[ZoNuLy] {kind} (by email, not saved): {first_line}"
    text = (f"{why}\n\n{kind} from {who}\nPage: {rec.get('page') or '—'}\nScreenshots attached: {len(images)}\n\n"
            f"{rec.get('message')}\n")
    body = _page(f"<p><b>{html.escape(why)}</b></p><p>{html.escape(kind)} from {html.escape(who)}<br>Page: "
                 f"{html.escape(rec.get('page') or '—')}<br>Screenshots attached: {len(images)}</p>"
                 + _quote(rec.get("message") or ""))
    attachments = _attachments(images)
    sent = 0
    for to in sorted(admins()):
        try:
            _send(to, (subject, text, body), request, attachments=attachments)
            sent += 1
        except Exception as e:  # noqa: BLE001
            log.warning("reports: fallback mail to %s failed: %s", to, e)
    if not sent:
        raise StoreError("the report could be neither stored nor mailed")
    log.info("reports: %s from %s sent by email (not stored), %d screenshot(s)", rec["kind"], rec["email"], len(images))
    return for_user({**rec, "id": "", "files": images}) | {"id": None, "saved": False}


def mine(user: dict, request=None) -> list[dict]:
    return [for_user(r) for r in get_store().list(user["email"], request=request)]


def everything(request=None, status: str | None = None) -> dict:
    rows = get_store().list(None, request=request)
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
    if status in STATUSES:
        rows = [r for r in rows if r["status"] == status]
    return {"counts": counts, "reports": [for_admin(r) for r in rows]}


def set_status(rid: str, status: str, note: str | None = None, request=None) -> dict | None:
    """The admin moves a report on. Resolving mails the user once; a failed mail is recorded and retried by
    resolving again."""
    if status not in STATUSES:
        raise ReportError("Unknown status.")
    st = get_store()
    rec = st.get(rid, request=request)
    if rec is None:
        return None
    if note is not None:
        note = str(note).strip()[:MAX_TEXT] or None
        rec["note"] = note
    rec["status"] = status
    if status == "working" and not rec.get("working_at"):
        rec["working_at"] = _now()
    if status == "resolved":
        rec["resolved_at"] = rec.get("resolved_at") or _now()
        if not rec.get("emailed_at"):
            try:
                _send(rec["email"], resolved_mail(rec), request)
                rec["emailed_at"], rec["mail_error"] = _now(), None
            except Exception as e:  # noqa: BLE001 — recorded; resolving again retries
                rec["mail_error"] = f"{type(e).__name__}: {str(e)[:200]}"
                log.warning("reports: resolved mail for #%s not sent: %s", rid, e)
    st.update(rec, request=request)
    return for_admin(rec)


def image(rid: str, n: int, user: dict, request=None) -> tuple[bytes, str] | None:
    """Screenshot n of a report, for its author or an admin; None otherwise."""
    st = get_store()
    rec = st.get(rid, request=request)
    if rec is None or not (rec.get("email") == user["email"] or is_admin(user)):
        return None
    files = rec.get("files") or []
    if not 0 <= n < len(files):
        return None
    return st.read_image(files[n]["id"], request=request), files[n].get("mime") or "image/png"


__all__ = ["create", "mine", "everything", "set_status", "image", "viewer", "is_admin", "ReportError"]
