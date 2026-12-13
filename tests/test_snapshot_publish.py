"""2026-12-08: the public instance's snapshot is rebuilt, uploaded and deployed every day
(jobhunter/snapshot_publish.py, scripts/pick_snapshot.py)."""

from __future__ import annotations

import gzip
import importlib.util
import json
import sqlite3
import subprocess
from pathlib import Path

from jobhunter import ROOT, access, schedule, snapshot_publish as sp

_spec = importlib.util.spec_from_file_location("pick_snapshot", ROOT / "scripts" / "pick_snapshot.py")
pick = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pick)


def test_the_release_copy_ships_only_when_newer_and_cut_for_this_schema():
    old = {"built_at": "2026-12-07T04:53:16+00:00", "schema": "abc"}
    new = {"built_at": "2026-12-08T02:45:00+00:00", "schema": "abc", "git_sha": "4ec269f"}
    assert pick.choose(old, new, "abc")[0] == "release"
    assert pick.choose(new, old, "abc")[0] == "committed"                  # the committed one is newer (a PR)
    assert pick.choose(old, new | {"schema": "zzz"}, "abc")[0] == "committed"   # cut from another branch's code
    assert pick.choose(old, None, "abc")[0] == "committed"
    assert pick.choose(None, new, "abc")[0] == "release"


def test_the_stamp_is_read_from_inside_the_snapshot(tmp_path):
    db = tmp_path / "s.db"
    con = sqlite3.connect(db)
    con.execute("create table setting (key text primary key, value text)")
    con.execute("insert into setting values (?, ?)", (pick.META_KEY, json.dumps({"built_at": "x", "schema": "s"})))
    con.commit()
    con.close()
    gz = tmp_path / "s.db.gz"
    gz.write_bytes(gzip.compress(db.read_bytes()))
    assert pick.stamp_of(gz) == {"built_at": "x", "schema": "s"}
    bad = tmp_path / "bad.gz"
    bad.write_bytes(b"not gzip")
    assert pick.stamp_of(bad) is None


def _fake_publish(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "OUT", tmp_path / "demo.db")

    def fake_build():
        (tmp_path / "demo.db").write_bytes(b"x")
        (tmp_path / "demo.db.gz").write_bytes(b"y")
        return {"built": True}

    monkeypatch.setattr(sp, "build", fake_build)
    pushed, ran = [], []
    monkeypatch.setattr(sp.ap, "push", lambda path, url=None: pushed.append((path.name, url)) or {"pushed": True})
    monkeypatch.setattr(sp.ap, "publish", lambda: {"pushed": True})
    monkeypatch.setattr(sp.ap, "_gh", lambda: "gh")
    monkeypatch.setattr(sp.ap, "_run", lambda args, timeout=60: ran.append(args[1:]) or
                        subprocess.CompletedProcess(args, 0, "", ""))
    return pushed, ran


def test_upload_to_the_data_repo_and_leave_the_deploy_to_the_cron(monkeypatch, tmp_path):
    """PLAN.md §10 (2026-12-12): the files go to Tejmul/zonuly-data; the publisher's token cannot start the deploy
    in Tejmul/Zonuly, and does not try — snapshot.yml's daily cron does it. The run still counts as published."""
    monkeypatch.setattr(sp, "START_WORKFLOW", False)
    pushed, ran = _fake_publish(monkeypatch, tmp_path)
    out = sp.run()
    assert [n for n, _ in pushed] == ["demo.db.gz"] and "zonuly-data" in pushed[0][1]
    assert ran == [] and out["deploy"]["skipped"] and "error" not in out


def test_the_config_sends_the_files_to_the_data_repo_and_the_cron_deploys():
    import yaml

    assert sp.ap.REPO == "Tejmul/zonuly-data" and sp.CODE_REPO == "Tejmul/Zonuly" and sp.START_WORKFLOW is False
    wf = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github/workflows/snapshot.yml").read_text())
    assert wf[True]["schedule"] == [{"cron": "30 4 * * *"}]                  # 10:00 IST
    assert "schedule" in wf["jobs"]["deploy"]["if"]


def test_build_upload_then_deploy(monkeypatch, tmp_path):
    """With start_workflow on (a token with Actions: write on the code repo), the deploy is started there."""
    monkeypatch.setattr(sp, "START_WORKFLOW", True)
    monkeypatch.setattr(sp, "OUT", tmp_path / "demo.db")

    def fake_build():
        (tmp_path / "demo.db").write_bytes(b"x")
        (tmp_path / "demo.db.gz").write_bytes(b"y")
        return {"built": True}

    monkeypatch.setattr(sp, "build", fake_build)
    pushed, ran = [], []
    monkeypatch.setattr(sp.ap, "push", lambda path, url=None: pushed.append(path.name) or {"pushed": True})
    monkeypatch.setattr(sp.ap, "publish", lambda: {"pushed": True})
    monkeypatch.setattr(sp.ap, "_gh", lambda: "gh")
    monkeypatch.setattr(sp.ap, "_run", lambda args, timeout=60: ran.append(args[1:]) or
                        subprocess.CompletedProcess(args, 0, "", ""))
    out = sp.run()
    assert pushed == ["demo.db.gz"] and ran == [["workflow", "run", sp.WORKFLOW, "-R", "Tejmul/Zonuly", "--ref", "main"]]
    assert out["deploy"]["started"]
    assert not (tmp_path / "demo.db").exists() and (tmp_path / "demo.db.gz").exists()   # the 220 MB file goes


def test_a_failed_build_neither_uploads_nor_deploys(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "OUT", tmp_path / "demo.db")
    monkeypatch.setattr(sp, "build", lambda: {"built": False, "error": "over the size limit"})
    monkeypatch.setattr(sp.ap, "push", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no upload")))
    out = sp.run()
    assert "deploy" not in out and "size limit" in out["error"]


def test_never_from_the_public_instance(monkeypatch):
    monkeypatch.setattr(access, "PUBLIC", True)
    assert "error" in sp.run()


def test_the_job_is_on_the_timetable():
    assert schedule.RUNNERS["snapshot.publish"] == "jobhunter.snapshot_publish:run"
    assert schedule.JOBS["snapshot.publish"]["at"] == "08:12"


def test_the_snapshot_is_built_from_the_database_this_machine_uses(monkeypatch, tmp_path):
    """2026-12-13: on the VM the database is ZONULY_DB_PATH (/var/lib/zonuly), not beside the code; the builder looked
    beside the code, found nothing, and the public site stood still at 12 Dec."""
    from jobhunter.db import DB_PATH

    monkeypatch.setattr(sp, "OUT", tmp_path / "demo.db")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "stop here")

    monkeypatch.setattr(sp.subprocess, "run", fake_run)
    out = sp.build()
    cmd = seen[0]
    assert cmd[cmd.index("--src") + 1] == str(DB_PATH)
    assert out == {"built": False, "error": "stop here"}


def test_the_builder_default_follows_zonuly_db_path(tmp_path):
    """Run by hand on the VM, scripts/make_demo_db.py reads the same database the app does."""
    import os
    import sys

    env = {**os.environ, "ZONULY_DB_PATH": str(tmp_path / "elsewhere.db")}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_demo_db.py"), "--out", str(tmp_path / "d.db")],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode != 0 and f"no database at {tmp_path / 'elsewhere.db'}" in r.stderr
