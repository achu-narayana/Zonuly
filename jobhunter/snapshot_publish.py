"""The public instance catches up every day (2026-12-08, his ask: "the apply list and other list should get updated
daily based on cron jobs and scrapes").

Until now the public instance served demo.db.gz as committed by hand in a PR (the last one cut 7 Dec), so every list
on it stood still while the scrapers ran here. This job, at `schedule.jobs.snapshot.publish` (08:12 IST, after the
night's polls, the index crawl and the 07:30 apply list):

1. builds the snapshot with scripts/make_demo_db.py — the same clearing, masking and size limit as always — into
   data/public/demo.db(.gz), never over the committed demo.db.gz;
2. uploads demo.db.gz as an asset of the GitHub release `public-data` (apply_publish.push: replaced in place, so the
   repository does not grow by 40 MB a day), and apply.json beside it;
3. starts the deploy workflow (`gh workflow run snapshot.yml --ref main`). The workflow's
   scripts/pick_snapshot.py ships the release copy when it is newer than the committed one AND was cut for the
   schema the code on main declares; otherwise the committed one. So a PR that changes the schema still ships its
   own snapshot, and a copy built from a branch never reaches production.

Needs the gh CLI signed in (his sign-in; apply_publish strips the scrapers' token). Never on the public instance.
Layering: deployment level — runs a script and gh; the schedule above.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time

from jobhunter import CONFIG, ROOT, access
from jobhunter import apply_publish as ap

log = logging.getLogger(__name__)

_C = ((CONFIG.get("today10") or {}).get("publish") or {})
WORKFLOW = str(_C.get("workflow", "snapshot.yml"))
#: 2026-12-12 (deploy/oracle/PLAN.md §10): the deploy workflow lives in the code repo, the files in the data repo, and
#: the workflow starts on its own daily cron. The publisher starts it too only when told to (needs Actions: write).
CODE_REPO = str(_C.get("code_repo", "Tejmul/Zonuly"))
START_WORKFLOW = bool(_C.get("start_workflow", True))
OUT = ROOT / "data" / "public" / "demo.db"


def build() -> dict:
    """scripts/make_demo_db.py --out data/public/demo.db → the stamp, sizes, or the error it exited with."""
    from jobhunter.db import DB_PATH

    OUT.parent.mkdir(parents=True, exist_ok=True)
    # --src is the database this process uses (ZONULY_DB_PATH on the VM, /var/lib/zonuly/jobhunter.db), not the
    # script's default beside the code: on 2026-12-13 the VM's first publish found "no database at
    # /opt/zonuly/jobhunter.db" and the public site stood still at 12 Dec.
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_demo_db.py"), "--src", str(DB_PATH),
                        "--out", str(OUT)], cwd=ROOT, capture_output=True, text=True, timeout=3000)
    gz = OUT.with_name(OUT.name + ".gz")
    if r.returncode != 0 or not gz.exists():
        return {"built": False, "error": (r.stderr or r.stdout).strip()[-400:] or f"exit {r.returncode}"}
    stamp = next((ln.split("stamped", 1)[1].strip() for ln in r.stdout.splitlines() if "stamped" in ln), None)
    return {"built": True, "gz": str(gz), "gz_mb": round(gz.stat().st_size / 1_048_576, 1),
            "db_mb": round(OUT.stat().st_size / 1_048_576, 1), "stamp": stamp}


def deploy() -> dict:
    if not START_WORKFLOW:
        return {"started": False, "skipped": f"start_workflow is off: {WORKFLOW}'s daily cron deploys it"}
    gh = ap._gh()
    if gh is None:
        return {"started": False, "error": "the gh CLI is not installed"}
    r = ap._run([gh, "workflow", "run", WORKFLOW, "-R", CODE_REPO, "--ref", "main"])
    if r.returncode != 0:
        return {"started": False, "error": (r.stderr or r.stdout).strip()[:300]}
    return {"started": True, "workflow": WORKFLOW}


def run() -> dict:
    if access.PUBLIC:
        return {"error": "not from the public instance"}
    if not ap.ENABLED:
        return {"skipped": "today10.publish.enabled is off"}
    t0 = time.monotonic()
    out: dict = {"build": build()}
    if out["build"].get("built"):
        gz = OUT.with_name(OUT.name + ".gz")
        out["upload"] = ap.push(gz, f"https://github.com/{ap.REPO}/releases/download/{ap.TAG}/{gz.name}")
        out["apply"] = ap.publish()
        if out["upload"].get("pushed"):
            out["deploy"] = deploy()
            if out["deploy"].get("started"):
                # the fresh file now adds to this snapshot (jobhunter/fresh_publish.py); with the cron deploy it
                # reads what the public instance serves instead (fresh_publish.since)
                from jobhunter import fresh_publish

                fresh_publish.mark_snapshot(out["build"].get("stamp"))
    OUT.unlink(missing_ok=True)                         # 220 MB; the .gz stays until the next build
    out["seconds"] = round(time.monotonic() - t0, 1)
    dep = out.get("deploy") or {}
    ok = bool(dep.get("started") or (dep.get("skipped") and (out.get("upload") or {}).get("pushed")))
    if not ok:
        out["error"] = next((v["error"] for v in out.values() if isinstance(v, dict) and v.get("error")),
                            "not published")
    log.info("snapshot publish: %s", json.dumps(out)[:800])
    return out


__all__ = ["build", "deploy", "run"]
