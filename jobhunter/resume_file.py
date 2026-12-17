"""A stranger's resume file -> its text, checked (issue #104).

`resume.read_resume_text()` reads the owner's one resume from disk with pypdf. This module reads an uploaded file
that nobody has looked at: the bytes decide what it is (never the file name), it is size-capped before and after
unzipping, and it is refused — with a message the user can act on — when it is a scan, empty, or not a resume.

    PDF   LiteParse (github.com/run-llama/liteparse, Apache-2.0, in-process Rust/PDFium), OCR off: a text PDF reads
          in ~0.05 s with its link targets. pypdf when LiteParse is not installed or fails on the file.
          No OCR model runs (CLAUDE.md: no local model) — a scan is refused with "upload a text PDF".
    DOCX  python-docx: paragraphs, tables and hyperlink targets.
    TXT   UTF-8 (or Latin-1) text, Markdown included.

After the model has read the text (`resume.profile_from_text`), `ground()` drops every skill, employer, school and
project name that is not literally in the text: a field the resume does not show stays empty, never invented.

Nothing here logs the text, and nothing here talks to the network.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from typing import Any

log = logging.getLogger(__name__)

#: the file as sent; a 1-2 page resume is 50-500 KB
MAX_BYTES = 2_000_000
#: a DOCX is a zip: its unpacked size is capped too, so a zip bomb is refused before python-docx opens it
MAX_UNZIPPED = 20_000_000
#: what reaches the model (resume.profile_from_text keeps the first 9,000 characters anyway)
MAX_TEXT = 30_000
#: fewer readable characters than this per page = a scanned image, not a text PDF
SCAN_CHARS_PER_PAGE = 200
#: a resume says at least this much
MIN_CHARS = 300

KINDS = {"pdf": "application/pdf",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "txt": "text/plain"}


class ResumeFileError(ValueError):
    """A file we will not parse, with the sentence to show the user. `code` is for the API and the tests."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


SCANNED = ("scanned", "This looks like a scanned image, so no text could be read from it. "
                      "Please upload a text PDF (export it from Word, Google Docs or LaTeX) or a .docx file.")


def sniff(data: bytes) -> str:
    """What the bytes are: pdf | docx | txt. Raises ResumeFileError for anything else."""
    if not data:
        raise ResumeFileError("empty", "That file is empty.")
    if len(data) > MAX_BYTES:
        raise ResumeFileError("too_large", f"That file is over {MAX_BYTES // 1_000_000} MB. A resume is usually "
                                           "well under 1 MB: please upload a smaller PDF or .docx.")
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = set(z.namelist())
                if "word/document.xml" in names:
                    if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                        raise ResumeFileError("too_large", "That .docx unpacks to far more than a resume does.")
                    return "docx"
        except zipfile.BadZipFile:
            pass
        raise ResumeFileError("unsupported", "That file isn't a PDF or a Word (.docx) document.")
    if data.startswith((b"\xd0\xcf\x11\xe0",)):                   # the old binary .doc
        raise ResumeFileError("unsupported", "That's an old Word .doc file. Please save it as .docx or PDF.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ResumeFileError("unsupported", "That file isn't a PDF, a Word (.docx) document or plain text.") from None
    printable = sum(ch.isprintable() or ch in "\n\r\t" for ch in text)
    if printable < 0.97 * len(text):
        raise ResumeFileError("unsupported", "That file isn't a PDF, a Word (.docx) document or plain text.")
    return "txt"


def _pdf_liteparse(data: bytes) -> tuple[str, int, list[str]]:
    from liteparse import LiteParse

    lp = LiteParse(ocr_enabled=False, extract_annotations=True, quiet=True, max_pages=8)
    r = lp.parse(data)
    links = []
    for page in r.pages:
        for a in page.annotations or []:
            if getattr(a, "uri", None) and a.uri not in links:
                links.append(a.uri)
    return r.text or "", max(1, r.total_pages or len(r.pages)), links


def _pdf_pypdf(data: bytes) -> tuple[str, int, list[str]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = reader.pages[:8]
    text = "\n".join((p.extract_text() or "") for p in pages)
    links: list[str] = []
    for page in pages:
        for annot in page.get("/Annots") or []:
            try:
                uri = (annot.get_object().get("/A") or {}).get("/URI")
            except Exception:  # noqa: BLE001 — malformed annotations are common
                continue
            if uri and str(uri) not in links:
                links.append(str(uri))
    return text, max(1, len(reader.pages)), links


def _pdf(data: bytes) -> tuple[str, str]:
    """(text, extractor). LiteParse first; pypdf when LiteParse is missing or refuses the file."""
    try:
        text, pages, links = _pdf_liteparse(data)
        how = "liteparse"
    except Exception as e:  # noqa: BLE001 — ImportError on a build without the wheel, ParseError on odd files
        log.info("resume_file: liteparse unavailable or failed (%s), using pypdf", type(e).__name__)
        try:
            text, pages, links = _pdf_pypdf(data)
        except Exception as e2:  # noqa: BLE001
            if "encrypt" in str(e2).lower() or "password" in str(e2).lower():
                raise ResumeFileError("encrypted", "That PDF is password-protected. Please upload one without a "
                                                   "password.") from None
            raise ResumeFileError("unreadable", "That PDF couldn't be read. Please export it again and upload "
                                                "the new file.") from None
        how = "pypdf"
    if len(_clean(text)) < SCAN_CHARS_PER_PAGE * min(pages, 2):
        raise ResumeFileError(*SCANNED)
    if links:
        text += "\n\nLINKS FOUND IN DOCUMENT:\n" + "\n".join(links)
    return text, how


def _docx(data: bytes) -> str:
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    try:
        d = docx.Document(io.BytesIO(data))
    except Exception:  # noqa: BLE001
        raise ResumeFileError("unreadable", "That Word file couldn't be read. Please save it again, or upload "
                                            "a PDF.") from None
    parts = [p.text for p in d.paragraphs]
    for table in d.tables:
        for row in table.rows:
            cells = []
            for c in row.cells:
                if c.text not in cells:                         # merged cells repeat their text
                    cells.append(c.text)
            parts.append(" | ".join(cells))
    links = [r.target_ref for r in d.part.rels.values() if r.reltype == RT.HYPERLINK and r.is_external]
    text = "\n".join(parts)
    if links:
        text += "\n\nLINKS FOUND IN DOCUMENT:\n" + "\n".join(dict.fromkeys(links))
    return text


def _clean(text: str) -> str:
    text = text.replace("­", "").replace("ﬁ", "fi").replace("ﬂ", "fl").replace("\x00", "")
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def extract(data: bytes) -> dict[str, Any]:
    """{kind, mime, text, extractor, chars}. Raises ResumeFileError with the sentence to show."""
    kind = sniff(data)
    if kind == "pdf":
        text, how = _pdf(data)
    elif kind == "docx":
        text, how = _docx(data), "python-docx"
    else:
        text, how = data.decode("utf-8"), "text"
    text = _clean(text)[:MAX_TEXT]
    if len(text) < MIN_CHARS:
        if kind == "pdf":
            raise ResumeFileError(*SCANNED)
        raise ResumeFileError("too_short", "There's almost no text in that file. Please upload your full resume.")
    why = not_a_resume(text)
    if why:
        raise ResumeFileError("not_resume", why)
    return {"kind": kind, "mime": KINDS[kind], "text": text, "extractor": how, "chars": len(text)}


# ---------------------------------------------------------------- is it a resume at all?

_SECTIONS = re.compile(r"(?i)\b(education|experience|employment|internships?|projects?|skills|certifications?|"
                       r"achievements|summary|objective|publications|leadership|activities|awards|qualifications?|"
                       r"work history|career history|academic background|technical skills|profile)\b")
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|linkedin\.com/|github\.com/|\+?\d[\d\s().-]{8,}\d")
_YEARS = re.compile(r"\b(19[89]\d|20[0-4]\d)\b")
_ROLES = re.compile(r"(?i)\b(intern|engineer|developer|analyst|manager|designer|scientist|consultant|associate|"
                    r"b\.?tech|b\.?e\b|b\.?sc|m\.?tech|m\.?sc|mba|bachelor|master|university|college|institute)\b")
_NOT_RESUME = re.compile(r"(?i)\b(invoice|bill to|amount due|subtotal|tax invoice|gstin|purchase order|"
                         r"receipt|payment terms|terms and conditions|lorem ipsum)\b")
_SPACED = re.compile(r"\b(?:[A-Za-z] ){3,}[A-Za-z]\b")


def not_a_resume(text: str) -> str | None:
    """Why this text is clearly not a resume, or None. Decided before any model sees it, so an invoice or a page
    of prose never costs a model call — and kept loose on purpose: a real resume in an unusual layout (two
    columns, letter-spaced headings, "Work History") must get through. What passes here and still is not a
    resume is caught after the parse (`usable`)."""
    t = _SPACED.sub(lambda m: m.group(0).replace(" ", ""), text)       # "E X P E R I E N C E" -> EXPERIENCE
    sections = {m.group(1).lower() for m in _SECTIONS.finditer(t)}
    signals = (min(len(sections), 3) + bool(_CONTACT.search(t)) + (len(set(_YEARS.findall(t))) >= 1)
               + (len({m.group(1).lower() for m in _ROLES.finditer(t)}) >= 2))
    if len(_NOT_RESUME.findall(t)) >= 2 and len(sections) < 3:
        return "That looks like an invoice or another document, not a resume. Please upload your resume."
    if signals >= 3:
        return None
    return ("That doesn't look like a resume: we couldn't find experience, education, skills or contact details "
            "in it. Please upload your resume.")


# ---------------------------------------------------------------- grounding: never invented

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#.]+", " ", s.lower()).strip()


def _in(needle: Any, hay: str) -> bool:
    n = _norm(str(needle or ""))
    if not n:
        return False
    if f" {n} " in hay:
        return True
    # "Next.js" vs "NextJS", "Power BI" vs "PowerBI": only for names of more than one part — a squashed "java"
    # would be found inside "javascript", and "go" or "c" inside anything
    if "." in n and len(n) > 3 and f" {n.replace('.', '')} " in hay.replace(".", ""):
        return True                                                  # "Next.js" written "NextJS", "Node.js" "NodeJS"
    return " " in n and n.replace(" ", "") in hay.replace(" ", "")


def ground(profile: dict[str, Any], text: str) -> tuple[dict[str, Any], list[str]]:
    """The profile with every name the text does not contain taken out, and what was taken out.

    Skills, employers, schools, project names and target titles are checked word for word (case and punctuation
    ignored). Target titles are the model's judgement of the resume, so they are kept only if they share a word
    with the resume's own titles or headline. Free prose (summary, highlights) is the model's wording of the text
    and is kept."""
    hay = f" {_norm(text)} "
    dropped: list[str] = []
    p = dict(profile)

    skills = {}
    for group, items in (p.get("skills") or {}).items():
        if not isinstance(items, list):
            continue
        keep = []
        for s in items:
            if _in(s, hay):
                keep.append(s)
            else:
                dropped.append(f"skill:{s}")
        skills[group] = keep
    p["skills"] = skills

    def rows(key: str, field: str) -> list:
        out = []
        for r in p.get(key) or []:
            if isinstance(r, dict) and _in(r.get(field), hay):
                out.append(r)
            elif isinstance(r, dict):
                dropped.append(f"{key}:{r.get(field)}")
        return out

    p["experience"] = rows("experience", "company")
    p["education"] = rows("education", "institution")
    p["projects"] = rows("projects", "name")
    for pr in p["projects"]:
        pr["tech"] = [t for t in pr.get("tech") or [] if _in(t, hay)]

    own = " ".join([p.get("headline") or ""] + [e.get("title") or "" for e in p["experience"]]).lower()
    own_words = {w for w in re.findall(r"[a-z]{3,}", own)}
    titles = []
    for t in p.get("target_titles") or []:
        if own_words & set(re.findall(r"[a-z]{3,}", str(t).lower())):
            titles.append(t)
        else:
            dropped.append(f"title:{t}")
    p["target_titles"] = titles
    p["links"] = [u for u in p.get("links") or []
                  if _in(re.sub(r"^https?://(www\.)?", "", str(u)).rstrip("/"), hay)]
    for key in ("email", "phone"):
        if p.get(key) and not _in(p[key], hay):
            dropped.append(f"{key}")
            p[key] = None
    return p, dropped


def usable(profile: dict[str, Any]) -> str | None:
    """Why a parsed profile is not a resume after all, or None — the second check, after the model."""
    skills = [s for g in (profile.get("skills") or {}).values() if isinstance(g, list) for s in g]
    if not (profile.get("experience") or profile.get("education") or profile.get("projects")) and len(skills) < 3:
        return ("We couldn't find your experience, education or skills in that file. "
                "Please check it is your resume and upload it again.")
    return None
