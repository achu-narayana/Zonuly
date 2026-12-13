"""Dead-man's switch pings (2026-12-06, upgrade brief WP2) — Healthchecks (healthchecks.io, open
source; the hosted free tier now, self-hosted later): when a scheduled job does not ping on time,
Healthchecks alerts by email / Telegram even while the dashboard is closed or the laptop asleep.

Off until a check URL is configured — nothing leaves the machine before that. Per job, the first
of: env `ZONULY_HC_<JOB>` (job upper-cased, dots → underscores, e.g. ZONULY_HC_TICK_FREE), then
config `healthchecks.urls.<job>`. A check URL is a secret-ish capability, so env is preferred.

ping(job, "start" | "success" | "fail") — Healthchecks measures run time from start to success and
flags a fail at once. Never raises; a ping that fails is logged at debug and forgotten.
"""

from __future__ import annotations

import logging
import os

from jobhunter import CONFIG

log = logging.getLogger(__name__)

_HC = CONFIG.get("healthchecks") or {}
TIMEOUT_S = float(_HC.get("timeout_seconds", 5))
_SUFFIX = {"start": "/start", "success": "", "fail": "/fail"}


def url_for(job: str) -> str | None:
    """The configured check URL for a job, or None (pinging off)."""
    env = os.environ.get("ZONULY_HC_" + job.upper().replace(".", "_").replace("-", "_"), "").strip()
    if env:
        return env
    return ((_HC.get("urls") or {}).get(job) or "").strip() or None


def ping(job: str, what: str = "success", body: str | None = None) -> bool:
    """Ping the job's check (start | success | fail). True when a ping went out and was accepted. A body (what
    went wrong) is posted with the ping, and Healthchecks puts it in the alert email; it keeps the first 100 kB."""
    base = url_for(job)
    if not base or what not in _SUFFIX:
        return False
    try:
        import httpx

        url = base.rstrip("/") + _SUFFIX[what]
        if body:
            r = httpx.post(url, content=body.encode()[:100_000], timeout=TIMEOUT_S)
        else:
            r = httpx.get(url, timeout=TIMEOUT_S)
        return r.status_code < 400
    except Exception as e:  # noqa: BLE001 — a ping must never fail a job
        log.debug("healthchecks ping %s/%s failed: %s", job, what, e)
        return False


__all__ = ["ping", "url_for"]
