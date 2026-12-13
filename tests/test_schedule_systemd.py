"""2026-12-12 (Oracle 24/7, deploy/oracle/PLAN.md, Tejmul's OK): the config.yaml timetable as systemd units — the same
times launchd uses, a hard timeout, health pings, and never a job that sends mail or spends money."""

from __future__ import annotations

import pytest

from jobhunter import schedule

U = {"user": "zonuly", "home": "/var/lib/zonuly"}


def test_on_calendar_matches_each_kind_of_spec():
    assert schedule.on_calendar({"minutes": [5, 35]}) == ["*-*-* *:05:00", "*-*-* *:35:00"]
    assert schedule.on_calendar({"every_hours": 3, "start_hour": 2, "minute": 45}) == [
        f"*-*-* {h:02d}:45:00" for h in (2, 5, 8, 11, 14, 17, 20, 23)]
    assert schedule.on_calendar({"at": "00:30"}) == ["*-*-* 00:30:00"]
    assert schedule.on_calendar({"at": "03:30", "weekday": 0}) == ["Sun *-*-* 03:30:00"]
    every45 = schedule.on_calendar({"every_minutes": 45, "minute": 22})
    assert every45[:3] == ["*-*-* 00:22:00", "*-*-* 01:07:00", "*-*-* 01:52:00"] and len(every45) == 32
    # a machine off IST: the same moments, in its own wall time (IST 00:30 = UTC 19:00 the day before)
    assert schedule.on_calendar({"at": "00:30"}, shift_min=-330) == ["*-*-* 19:00:00"]
    assert schedule.on_calendar({"at": "04:47", "weekday": 1}, shift_min=-330) == ["Sun *-*-* 23:17:00"]


def test_a_timed_job_is_a_oneshot_with_a_hard_timeout_pings_and_its_own_log():
    units = schedule.systemd_units("poll.hot", schedule.JOBS["poll.hot"], **U)
    svc, timer = units["zonuly-poll-hot.service"], units["zonuly-poll-hot.timer"]
    assert svc.startswith(schedule.GENERATED)
    assert "Type=oneshot" in svc and "User=zonuly" in svc and "EnvironmentFile=-/etc/zonuly/zonuly.env" in svc
    assert f"TimeoutStartSec={2 * schedule.JOBS['poll.hot']['budget_seconds']}" in svc
    assert "scripts/run.py schedule run poll.hot" in svc
    assert "hc-ping.sh poll.hot start" in svc and "hc-ping.sh poll.hot ${SERVICE_RESULT}" in svc
    assert "StandardOutput=append:" in svc and svc.count("logs/poll-hot.log") == 2
    assert "/var/lib/zonuly/.local/bin" in svc               # agent-reach, yt-dlp (uv tools)
    assert "Persistent=true" not in timer                     # a 3-hourly job just waits for its next slot
    assert "Unit=zonuly-poll-hot.service" in timer and "WantedBy=timers.target" in timer


def test_daily_jobs_catch_up_after_downtime_and_the_backup_uploads_off_box():
    units = schedule.systemd_units("backup", schedule.JOBS["backup"], **U)
    assert "Persistent=true" in units["zonuly-backup.timer"]
    assert "ExecStartPost=" in units["zonuly-backup.service"]
    assert units["zonuly-backup.service"].split("ExecStartPost=")[1].split("\n")[0].endswith("deploy/oracle/backup.sh")


def test_the_tick_pings_healthchecks_itself_so_the_unit_does_not():
    svc = schedule.systemd_units("tick.free", schedule.JOBS["tick.free"], **U)["zonuly-tick-free.service"]
    assert "hc-ping.sh" not in svc and "tick run --kind free" in svc


def test_the_bluesky_listener_is_a_service_systemd_keeps_running():
    units = schedule.systemd_units("social.bluesky", schedule.JOBS["social.bluesky"], **U)
    assert list(units) == ["zonuly-social-bluesky.service"]
    svc = units["zonuly-social-bluesky.service"]
    assert "Type=simple" in svc and "Restart=always" in svc and "WantedBy=multi-user.target" in svc


def test_the_api_listens_on_the_loopback_only_and_never_public():
    svc = schedule.api_unit(**U)["zonuly-api.service"]
    assert "--host 127.0.0.1" in svc and "Environment=ZONULY_PUBLIC=" in svc


@pytest.mark.parametrize("job", sorted(schedule.SYSTEMD_REFUSED))
def test_jobs_that_send_or_spend_are_refused_by_name(job):
    keep, out = schedule.systemd_jobs([job])
    assert keep == [] and "refused" in out[job]


def test_all_means_every_enabled_job_and_nothing_refused_or_off():
    keep, _ = schedule.systemd_jobs(None)
    assert set(keep) == {n for n, s in schedule.JOBS.items() if s.get("enabled")} - schedule.SYSTEMD_REFUSED
    assert "tick.free" in keep and "people.github" in keep and "social.bluesky" in keep
    assert not set(keep) & schedule.SYSTEMD_REFUSED


def test_install_writes_the_units_and_removes_only_its_own_stale_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    (tmp_path / "zonuly-old-job.timer").write_text(schedule.GENERATED + "\n[Timer]\n")
    (tmp_path / "zonuly-handmade.service").write_text("[Service]\n")        # not ours: left alone
    out = schedule.install_systemd(None, unit_dir=tmp_path, **U)
    names = {p.name for p in tmp_path.iterdir()}
    assert "zonuly-tick-free.timer" in names and "zonuly-api.service" in names
    assert "zonuly-social-bluesky.service" in names and "zonuly-social-bluesky.timer" not in names
    assert "zonuly-old-job.timer" not in names and out["removed"] == ["zonuly-old-job.timer"]
    assert "zonuly-handmade.service" in names
    assert not any(n.startswith("zonuly-tick-send") or n.startswith("zonuly-apify") for n in names)
    gone = schedule.uninstall(unit_dir=tmp_path)
    assert "zonuly-tick-free.timer" in gone["removed"] and {p.name for p in tmp_path.iterdir()} == {"zonuly-handmade.service"}


def test_systemd_install_is_refused_on_the_mac(monkeypatch):
    monkeypatch.setattr(schedule.sys, "platform", "darwin")
    assert "error" in schedule.install_systemd(None, dry_run=True)


def test_forbidden_jobs_stay_off_even_when_config_turns_them_on_and_the_timers_are_reinstalled(tmp_path, monkeypatch):
    """Tejmul, 2026-12-12: "Does a test check that Apify, the paid tick, the send agent and the X session can't run
    even if they're turned on in config.yaml and the timers are reinstalled?" """
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    jobs = dict(schedule.JOBS)
    for name, cmd in {"tick.send": ["tick", "run", "--kind", "send"], "tick.paid": ["tick", "run", "--kind", "paid"],
                      "apify": ["tick", "run", "--kind", "apify"], "referrals": ["referrals", "run"],
                      "shortlist": ["tick", "run", "--kind", "shortlist"]}.items():
        jobs[name] = {"label": f"com.zonuly.{name}", "command": cmd, "minutes": [1], "budget_seconds": 60,
                      "lock": "none", "enabled": True}
    for name in ("social.x", "social.x_api"):
        jobs[name] = {**jobs[name], "enabled": True}
    monkeypatch.setattr(schedule, "JOBS", jobs)
    for _ in range(2):                                    # installed, then reinstalled
        out = schedule.install_systemd(None, unit_dir=tmp_path, **U)
    explicit = schedule.install_systemd(["tick.send", "apify", "social.x", "tick.paid"], unit_dir=tmp_path, **U)
    assert all("refused" in explicit[n] for n in ("tick.send", "apify", "social.x", "tick.paid"))
    text = "\n".join(p.read_text() for p in tmp_path.iterdir())
    for bad in ("--kind send", "--kind paid", "--kind apify", "--kind shortlist", "referrals run", "social.x"):
        assert bad not in text, bad
    assert all("refused" in out[n] for n in ("tick.send", "tick.paid", "apify", "referrals", "shortlist", "social.x"))


def test_every_unit_forbids_sending_whatever_config_says():
    units = {}
    for n in schedule.systemd_jobs(None)[0]:
        units.update(schedule.systemd_units(n, schedule.JOBS[n], **U))
    units.update(schedule.api_unit(**U))
    services = [t for f, t in units.items() if f.endswith(".service")]
    assert services and all("Environment=ZONULY_SENDING_DISABLED=1" in t for t in services)
    # EnvironmentFile= overrides Environment=, so every unit also refuses to START unless the switch it ends up
    # with is exactly 1 (review 2026-12-12). $$ is systemd's literal $, so the shell sees ${ZONULY_SENDING_DISABLED}.
    assert all(schedule.SENDING_GUARD in t for t in services)
    assert 'test "$${ZONULY_SENDING_DISABLED}" = 1' in schedule.SENDING_GUARD


def test_the_backup_is_restored_and_checked_every_morning_in_a_free_slot(tmp_path, monkeypatch):
    """Tejmul, 2026-12-12: "Should the restore check run on a schedule, not just by hand?" """
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    schedule.install_systemd(None, unit_dir=tmp_path, **U)
    svc = (tmp_path / "zonuly-backup-verify.service").read_text()
    timer = (tmp_path / "zonuly-backup-verify.timer").read_text()
    assert "deploy/oracle/verify-backup.sh" in svc and "hc-ping.sh backup.verify" in svc
    # 06:10 IST, in this machine's clock (a UTC CI runner gets 00:40; the VM is set to IST and gets 06:10)
    want = schedule.on_calendar(schedule.VM_JOBS["backup.verify"], schedule._ist_offset_minutes())
    assert f"OnCalendar={want[0]}" in timer and "Persistent=true" in timer
    assert schedule.on_calendar(schedule.VM_JOBS["backup.verify"]) == ["*-*-* 06:10:00"]
    taken = set().union(*(schedule._start_minutes(s) for s in schedule.JOBS.values() if s.get("enabled")))
    assert schedule._start_minutes(schedule.VM_JOBS["backup.verify"]).isdisjoint(taken)


def _run_script(script, tmp_path, remote):
    """Run a deploy/oracle backup script with a fake rclone that lists `remote` (or none)."""
    import os
    import stat
    import subprocess
    from pathlib import Path

    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "rclone").write_text('#!/bin/sh\n[ "$1" = listremotes ] && { [ -n "$FAKE_REMOTE" ] && echo "$FAKE_REMOTE"; '
                                 'exit 0; }\nexit 0\n')
    (fake / "rclone").chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "FAKE_REMOTE": remote, "ZONULY_DB_PATH": "/nonexistent",
           "TMPDIR": str(tmp_path)}
    root = Path(__file__).resolve().parents[1]
    return subprocess.run(["bash", str(root / "deploy" / "oracle" / script)], env=env, capture_output=True, text=True)


def test_backup_upload_without_drive_is_local_only_not_a_failure(tmp_path):
    r = _run_script("backup.sh", tmp_path, "")
    assert r.returncode == 0 and "Drive not set up yet" in r.stdout


def test_backup_verify_without_drive_is_not_a_failure_but_with_drive_and_no_backup_it_is(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r = _run_script("verify-backup.sh", tmp_path / "a", "")
    assert r.returncode == 0 and "Drive not set up yet" in r.stdout
    r = _run_script("verify-backup.sh", tmp_path / "b", "zdrive-crypt:")
    assert r.returncode == 1 and "no backups on" in r.stdout
