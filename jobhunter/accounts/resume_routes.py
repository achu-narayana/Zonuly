"""/api/auth/resume — upload, read, correct and delete your own resume (issue #104). The work is in resumes.py.

    PUT     {"name": "cv.pdf", "data": "<base64 or a data: URL>"}  -> parsed and stored; your scores are redone
    GET                                                              -> the file's name and date, the profile, and
                                                                        which fields you corrected
    PATCH   {"fields": {"skills": {...}, "headline": "..."}}       -> your corrections (null = back to the parse)
    DELETE                                                           -> the file, the record, your profile and scores

JSON with base64, like the profile picture (routes.py /avatar): no multipart parser to add to the image.
Signed in only; the internal session (the API calling itself) is refused.
"""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from jobhunter import access, resume_file
from jobhunter.accounts import resumes

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["accounts"])


def _uid(request: Request) -> str:
    s = access.session_user(request.headers)
    uid = str((s or {}).get("uid") or "")
    if not s or not s.get("email") or uid in ("", "internal", "local"):
        raise HTTPException(401, "Sign in to manage your resume.")
    return uid


def _fail(e: resumes.ResumeError):
    """The sentence as the detail (the dashboard shows `detail` as text); the machine code in a header."""
    return HTTPException(e.status, str(e), headers={"X-Error-Code": e.code})


class ResumeUpload(BaseModel):
    name: str | None = None
    data: str


class ResumePatch(BaseModel):
    fields: dict[str, Any]


def _bytes(data: str) -> bytes:
    raw = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
    if len(raw) > (resume_file.MAX_BYTES * 4) // 3 + 8:
        raise HTTPException(422, "That file is over 2 MB. Please upload a smaller PDF or .docx.",
                            headers={"X-Error-Code": "too_large"})
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "That upload was damaged on the way. Please try again.",
                            headers={"X-Error-Code": "bad_upload"}) from None


@router.put("/resume")
def upload_resume(body: ResumeUpload, request: Request):
    """PUT /api/auth/resume — read your resume and fill your profile from it."""
    uid = _uid(request)
    try:
        return resumes.upload(uid, body.name, _bytes(body.data), request=request)
    except resumes.ResumeError as e:
        raise _fail(e) from None


@router.get("/resume")
def get_resume(request: Request):
    """GET /api/auth/resume — your parsed profile, or {"resume": null}."""
    try:
        return resumes.get(_uid(request), request=request)
    except resumes.ResumeError as e:
        raise _fail(e) from None


@router.patch("/resume")
def patch_resume(body: ResumePatch, request: Request):
    """PATCH /api/auth/resume — save your corrections; they survive the next upload."""
    try:
        return resumes.patch(_uid(request), body.fields, request=request)
    except resumes.ResumeError as e:
        raise _fail(e) from None


@router.delete("/resume")
def delete_resume(request: Request):
    """DELETE /api/auth/resume — remove the file and everything read from it."""
    try:
        return resumes.delete(_uid(request), request=request)
    except resumes.ResumeError as e:
        raise _fail(e) from None
