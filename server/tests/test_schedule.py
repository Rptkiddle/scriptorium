"""The schedule: the worker queues the surveillance and the backup once, at
the moments the settings name, and runs them as jobs."""

import datetime

from scriptorium_server import admin, jobs, schedule, settings, surveillance

MONDAY_3 = datetime.datetime(2026, 11, 30, 3, 0)


def current(tmp_path, **values):
    path = tmp_path / "settings.toml"
    for name, value in values.items():
        settings.set_value(name.replace("__", "."), value, path)
    return settings.load(path)


def test_the_moment_is_the_day_and_hour_of_the_settings(tmp_path):
    now = current(tmp_path)  # monday 03:00 by default
    assert schedule.moment(now, MONDAY_3) == MONDAY_3
    assert schedule.moment(now, MONDAY_3 - datetime.timedelta(minutes=1)) == \
        MONDAY_3 - datetime.timedelta(days=7)
    assert schedule.moment(now, datetime.datetime(2026, 12, 3, 12, 0)) == MONDAY_3
    assert schedule.moment(now, MONDAY_3, after=True) == MONDAY_3 + datetime.timedelta(days=7)
    friday = current(tmp_path, surveillance__day="friday", surveillance__hour=22)
    assert schedule.moment(friday, MONDAY_3, after=True) == datetime.datetime(2026, 12, 4, 22, 0)
    off = current(tmp_path, surveillance__day="off")
    assert schedule.moment(off, MONDAY_3) is None


def test_the_surveillance_and_the_backup_are_queued_once_at_their_moment(db, tmp_path):
    now = current(tmp_path)
    assert schedule.due(db, now, MONDAY_3 - datetime.timedelta(minutes=1)) == []  # a week old
    ids = schedule.due(db, now, MONDAY_3 + datetime.timedelta(seconds=40))
    rows = db.execute("SELECT kind, status, payload, member FROM jobs ORDER BY id").fetchall()
    assert len(ids) == 3 and [r["kind"] for r in rows] == ["surveillance", "acquisition", "backup"]
    assert rows[0]["payload"] == {"scheduled": "2026-11-30T03:00"} and rows[0]["member"] is None
    assert schedule.due(db, now, MONDAY_3 + datetime.timedelta(minutes=5)) == []  # not twice
    db.execute("UPDATE jobs SET status = 'done'")
    assert schedule.due(db, now, MONDAY_3 + datetime.timedelta(hours=2)) == []  # nor once done
    week_later = schedule.due(db, now, MONDAY_3 + datetime.timedelta(days=7, hours=1))
    assert len(week_later) == 3  # a worker that started an hour late still runs them


def test_a_moment_missed_by_more_than_the_grace_waits_for_next_week(db, tmp_path):
    now = current(tmp_path)
    assert schedule.due(db, now, MONDAY_3 + datetime.timedelta(hours=13)) == []
    off = current(tmp_path, surveillance__day="off", backup__day="off")
    assert schedule.due(db, off, MONDAY_3) == []


def test_a_daily_surveillance_has_a_moment_every_day(tmp_path):
    daily = current(tmp_path, surveillance__day="daily", surveillance__hour=5)
    thursday_noon = datetime.datetime(2026, 12, 3, 12, 0)
    assert schedule.moment(daily, thursday_noon) == datetime.datetime(2026, 12, 3, 5, 0)
    assert schedule.moment(daily, thursday_noon, after=True) == datetime.datetime(2026, 12, 4, 5, 0)
    assert schedule.moment(daily, datetime.datetime(2026, 12, 3, 4, 59)) == \
        datetime.datetime(2026, 12, 2, 5, 0)
    # the backup keeps its own day, at the same hour
    assert schedule.moment(daily, thursday_noon, of="backup") == datetime.datetime(2026, 11, 30, 5, 0)
    assert schedule.moment(daily, thursday_noon, after=True, of="backup") == \
        datetime.datetime(2026, 12, 7, 5, 0)


def test_a_daily_surveillance_runs_every_day_and_the_backup_once_a_week(db, tmp_path):
    daily = current(tmp_path, surveillance__day="daily", backup__day="wednesday")

    def kinds(ids):
        return [r["kind"] for r in db.execute(
            "SELECT kind FROM jobs WHERE id = ANY(%s) ORDER BY id", (ids,)).fetchall()]
    queued = [kinds(schedule.due(db, daily, MONDAY_3 + datetime.timedelta(days=d, minutes=1)))
              for d in range(8)]
    assert queued == [["surveillance", "acquisition"]] * 2 + \
        [["surveillance", "acquisition", "backup"]] + [["surveillance", "acquisition"]] * 5
    assert schedule.due(db, daily, MONDAY_3 + datetime.timedelta(days=7, minutes=2)) == []
    payloads = [r["payload"]["scheduled"] for r in db.execute(
        "SELECT payload FROM jobs WHERE kind = 'surveillance' ORDER BY id").fetchall()]
    assert payloads[:2] == ["2026-11-30T03:00", "2026-12-01T03:00"] and len(set(payloads)) == 8


def test_the_backup_runs_weekly_when_the_surveillance_is_off_or_on_another_day(db, tmp_path):
    off = current(tmp_path, surveillance__day="off")
    ids = schedule.due(db, off, MONDAY_3)
    assert [r["kind"] for r in db.execute("SELECT kind FROM jobs").fetchall()] == ["backup"]
    assert len(ids) == 1 and schedule.moment(off, MONDAY_3) is None
    friday = current(tmp_path, surveillance__day="friday", backup__day="off")
    assert schedule.due(db, friday, datetime.datetime(2026, 12, 4, 3, 5)) != []
    assert db.execute("SELECT count(*) AS n FROM jobs WHERE kind = 'backup'").fetchone()["n"] == 1


def test_the_worker_runs_a_surveillance_and_a_backup_as_jobs(db, empty_schema, tmp_path, monkeypatch):
    now = current(tmp_path, data__folder=str(tmp_path / "data"),
                  backup__folder=str(tmp_path / "backups"), sources__openalex_api_key="KEY",
                  surveillance__window_days=30, surveillance__max_cost=2, surveillance__parallel=3)
    asked = {}

    def surveil(conn, venues, run_dir, **options):
        asked.update(options, venues=len(venues), run_dir=run_dir)
        return {"since": "2026-10-31", "venues": 1, "requests": 1, "cost_usd": 0.0, "seconds": 1,
                "new": 4, "fetched": 9, "dry_run": options["dry_run"]}
    monkeypatch.setattr(surveillance, "surveil", surveil)
    db.execute("INSERT INTO venues (name, adapter, source_id, subscribed) VALUES"
               " ('A', 'openalex', 'S1', true), ('B', 'openalex', 'S2', false)")
    weekly = jobs.enqueue(db, "surveillance", {"scheduled": "2026-11-30T03:00"})
    backup = jobs.enqueue(db, "backup", {"scheduled": "2026-11-30T03:00"})
    db.commit()
    ran = jobs.run_worker(db, tmp_path / "data" / "runs", admin.job_handlers(now), until_idle=True)
    assert ran == 2
    assert asked["venues"] == 1 and asked["days"] == 30 and asked["api_key"] == "KEY"
    assert asked["parallel"] == 3 and asked["max_cost"] == 2.0 and asked["dry_run"] is False
    rows = {r["id"]: r for r in db.execute("SELECT * FROM jobs").fetchall()}
    assert rows[weekly]["status"] == "done" and "4 new" in rows[weekly]["summary"]
    assert rows[weekly]["run_dir"] == str(asked["run_dir"])
    assert jobs.read_manifest(asked["run_dir"])["status"] == "ok"
    assert rows[backup]["status"] == "done" and rows[backup]["summary"].startswith("Backup ")
    assert len(list((tmp_path / "backups" / "runs").iterdir())) == 1


def test_a_surveillance_that_stops_fails_its_job_without_showing_the_key(db, tmp_path, monkeypatch):
    now = current(tmp_path, data__folder=str(tmp_path / "data"), sources__openalex_api_key="KEY")

    def surveil(conn, venues, run_dir, **options):
        raise RuntimeError("https://api.openalex.org/works?api_key=KEY")
    monkeypatch.setattr(surveillance, "surveil", surveil)
    job = jobs.enqueue(db, "surveillance", {"dry_run": True})
    db.commit()
    jobs.run_worker(db, tmp_path / "data" / "runs", admin.job_handlers(now), until_idle=True)
    row = db.execute("SELECT status, error FROM jobs WHERE id = %s", (job,)).fetchone()
    assert row["status"] == "failed" and "KEY" not in row["error"]
    assert "RuntimeError" in row["error"]


def test_a_surveillance_without_a_key_fails_with_the_reason(db, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    now = current(tmp_path, data__folder=str(tmp_path / "data"))
    job = jobs.enqueue(db, "surveillance", {})
    db.commit()
    jobs.run_worker(db, tmp_path / "data" / "runs", admin.job_handlers(now), until_idle=True)
    row = db.execute("SELECT status, error FROM jobs WHERE id = %s", (job,)).fetchone()
    assert row["status"] == "failed" and "NoKey" in row["error"]


def test_the_worker_looks_at_the_schedule_before_the_queue(db, tmp_path):
    calls = []

    def before(conn):
        calls.append(1)
        if len(calls) == 1:
            jobs.enqueue(conn, "note", {})
            conn.commit()
        else:
            raise RuntimeError("a fault here does not stop the worker")
    done = []
    ran = jobs.run_worker(db, tmp_path, {"note": lambda conn, job: done.append(job.id) or "ok"},
                          until_idle=True, before=before)
    assert ran == 1 and len(done) == 1 and len(calls) == 2
