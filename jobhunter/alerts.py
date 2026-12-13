"""Tell Tejmul when something breaks, without Claude or the Mac (2026-12-13: *"set an alarm … from email or any
other source, it will notify me that this scraper stopped working or this VM stopped working"*).

One hourly pass on the machine that holds the lease (`run.py health --alert`, schedule job `health.alert`):

    red in health.evaluate()   (a scraper's last 2 runs failed, a job silent past twice its schedule, no new
                                company in 24 h, a stuck job, a locked database)
    + failed systemd units      (any zonuly-* unit, on the VM)

Anything red -> a Healthchecks `fail` ping for the check `health.alert`, with the list as its body; nothing red ->
a `success` ping. Healthchecks (the free plan) emails on the change: one mail when it turns red, one when it is
back — never one per hour. If the VM dies, the pings stop and the same check emails "down" after its grace time,
as tick.free does. Amber is not mailed: it is a slow day, not a fault (the Today page shows it).

The URL is ZONULY_HC_HEALTH_ALERT (heartbeat.url_for); no URL = the pass still runs and records, nothing is sent.
Nothing here mails directly — no SMTP credentials on the VM; Healthchecks is the messenger, and its integrations
(email, Telegram, ntfy …) decide where the alert lands.
"""

from __future__ import annotations

import logging
import shutil
import socket
import subprocess
import sys

log = logging.getLogger(__name__)

CHECK = "health.alert"


def failed_units() -> list[str]:
    """The zonuly-* systemd units in the failed state (empty off Linux or without systemd)."""
    if not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        return []
    try:
        out = subprocess.run(["systemctl", "list-units", "zonuly-*", "--failed", "--plain", "--no-legend"],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception as e:  # noqa: BLE001 — an alert pass must not die on its own probe
        log.debug("systemctl failed: %s", e)
        return []
    return [line.split()[0] for line in out.splitlines() if line.strip()]


def message(verdict: dict, units: list[str], host: str) -> str | None:
    """The alert text, or None when nothing is red. Pure."""
    reds = [b for b in verdict.get("broken", []) if b.get("status") == "red"]
    if not reds and not units:
        return None
    lines = [f"ZoNuLy on {host}: {len(reds) + len(units)} problem(s)", ""]
    for b in reds:
        lines.append(f"RED  {b['what']}: {b['why']}")
        if b.get("fix"):
            lines.append(f"     fix: {b['fix']}")
    for u in units:
        lines.append(f"FAILED UNIT  {u}   (journalctl -u {u} -n 50)")
    lines += ["", "Full report: python scripts/run.py health", "This mail comes once when it turns red, and once "
              "when it is fixed."]
    return "\n".join(lines)


def run(now=None) -> dict:
    """One pass: judge, then ping the check fail (with the reasons) or success. Recorded as a run."""
    from jobhunter import health, heartbeat
    from jobhunter.db import get_session, init_db
    from jobhunter.runs import track_run

    init_db()
    with track_run(CHECK, "audit") as r:
        with get_session() as s:
            v = health.evaluate(s, now, probes=True)
        units = failed_units()
        text = message(v, units, socket.gethostname())
        sent = heartbeat.ping(CHECK, "fail" if text else "success", text)
        reds = [b["what"] for b in v["broken"] if b["status"] == "red"]
        r.note(red=reds, failed_units=units, pinged=sent, configured=bool(heartbeat.url_for(CHECK)))
        return {"overall": v["overall"], "red": reds, "failed_units": units, "alert": bool(text), "pinged": sent}


__all__ = ["failed_units", "message", "run"]
