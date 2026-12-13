"""The admin command: members and keys, venues, jobs, settings."""

import pytest
from typer.testing import CliRunner

import logins
import scriptorium_server
from scriptorium_server import admin, db as database, jobs, members


@pytest.fixture
def run(db, empty_schema, tmp_path, monkeypatch):
    """Run the admin command against the test's own schema and settings file."""
    monkeypatch.setattr(admin, "connect", lambda: database.connect(*empty_schema))
    (tmp_path / "settings.toml").write_text('[embedding]\nwhen_idle = "off"\n')  # no model in these tests
    monkeypatch.setenv("SCRIPTORIUM_SETTINGS", str(tmp_path / "settings.toml"))

    def invoke(*args):
        result = CliRunner().invoke(admin.app, list(args))
        db.rollback()  # see what the command committed
        return result

    return invoke


def test_version_command_prints_the_version(run):
    result = run("version")
    assert result.exit_code == 0 and result.output.strip() == scriptorium_server.__version__


def test_migrate_reports_an_up_to_date_schema(run):
    assert "up to date" in run("migrate").output


def test_members_are_made_by_logging_in_and_listed_by_their_identifier(run, db):
    assert run("members", "add", "ada").exit_code == 2  # no such command: nobody is added by hand
    assert "No members" in run("members", "list").output
    logins.member(db, "ada")
    db.commit()
    listing = run("members", "list").output
    assert "ada" in listing and "active" in listing and "no login" not in listing
    assert "key_hash" not in str(db.execute("SELECT * FROM members").fetchall())  # no keys kept


def test_a_revoked_member_stays_listed_and_is_revoked_once(run, db):
    logins.member(db, "ada"), logins.member(db, "grace")
    db.commit()
    assert run("members", "revoke", "ada").exit_code == 0
    db.rollback()
    states = {m["name"]: bool(m["revoked_at"]) for m in members.listing(db)}
    assert states == {"ada": True, "grace": False}
    assert "revoked" in run("members", "list").output
    assert run("members", "revoke", "ada").exit_code == 1  # nothing left to revoke


def test_venues_are_subscribed_listed_and_unsubscribed(run, db):
    added = run("venues", "add", "Journal of Tests", "--adapter", "crossref",
                "--issn", "1234-5678", "--issn", "8765-4321", "--publisher", "Test Press",
                "--category", "Journals")
    assert added.exit_code == 0
    run("venues", "add", "Mega Journal", "--adapter", "openalex", "--needs-filter")
    listing = run("venues", "list").output
    assert "Journal of Tests\tcrossref\t1234-5678, 8765-4321\tnot yet surveilled" in listing
    assert "Mega Journal\topenalex\t-\tnot yet surveilled\tsocial-science papers only" in listing
    assert run("venues", "add", "X", "--adapter", "scopus").exit_code == 1
    assert run("venues", "remove", "journal of tests").exit_code == 0
    assert "Journal of Tests" not in run("venues", "list").output
    assert db.execute("SELECT count(*) AS n FROM venues").fetchone()["n"] == 2  # the row stays
    assert run("venues", "remove", "Journal of Tests").exit_code == 1


def test_subscribing_to_a_venue_items_already_use_keeps_its_row(run, db):
    venue = db.execute("INSERT INTO venues (name, publisher) VALUES ('Journal of Tests', 'P')"
                       " RETURNING id").fetchone()["id"]
    db.commit()
    run("venues", "add", "journal of tests", "--adapter", "crossref", "--issn", "1234-5678")
    row = db.execute("SELECT * FROM venues").fetchone()
    assert (row["id"], row["subscribed"], row["publisher"], row["issns"]) == (
        venue, True, "P", ["1234-5678"])


def test_jobs_list_shows_failures(run, db, tmp_path):
    jobs.enqueue(db, "extraction", {"file": "a.pdf"})
    jobs.enqueue(db, "extraction", {"file": "b.pdf"})
    jobs.finish(db, jobs.claim(db, tmp_path), error="ValueError: wrong paper\nmore detail")
    listing = run("jobs", "list").output
    assert listing.splitlines()[0] == "1 failed, 1 waiting"
    assert "1\textraction\tfailed" in listing and listing.count("ValueError: wrong paper") == 1
    assert "more detail" not in listing
    only_failed = run("jobs", "list", "--status", "failed").output
    assert "waiting\t" not in only_failed.split("\n", 1)[1]
    shown = run("jobs", "show", "1").output
    assert "more detail" in shown and str(tmp_path) in shown and "a.pdf" in shown
    assert run("jobs", "show", "99").exit_code == 1


def test_settings_are_shown_and_set(run):
    shown = run("settings", "show").output
    assert "limits.per_request = 1000" in shown and "sources.s2_api_key = not set" in shown
    changed = run("settings", "set", "limits.per_request", "250")
    assert changed.exit_code == 0 and changed.output.strip() == "limits.per_request = 250"
    secret = run("settings", "set", "sources.s2_api_key", "SECRET")
    assert secret.output.strip() == "sources.s2_api_key = set" and "SECRET" not in secret.output
    bad = run("settings", "set", "limits.per_request", "lots")
    assert bad.exit_code == 1 and "limits.per_request must be" in bad.output
    assert run("settings", "set", "limits.typo", "1").exit_code == 1


def test_worker_runs_the_waiting_jobs(run, db, tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "HANDLERS", {"note": lambda conn, job: "noted"})
    run("settings", "set", "data.folder", str(tmp_path))
    jobs.enqueue(db, "note", {})
    db.commit()
    assert run("worker", "--until-idle").output.strip() == "Ran 1 job(s)."
    row = db.execute("SELECT status, run_dir FROM jobs").fetchone()
    assert row["status"] == "done" and row["run_dir"].startswith(str(tmp_path / "runs" / "note"))


def test_a_failed_job_can_be_retried(run, db, tmp_path, monkeypatch):
    calls = []

    def flaky(conn, job):
        calls.append(job.id)
        if len(calls) == 1:
            raise RuntimeError("GROBID could not be reached")
        return "done now"

    monkeypatch.setattr(admin, "HANDLERS", {"flaky": flaky})
    run("settings", "set", "data.folder", str(tmp_path))
    job_id = jobs.enqueue(db, "flaky", {})
    db.commit()
    run("worker", "--until-idle")
    assert db.execute("SELECT status FROM jobs").fetchone()["status"] == "failed"
    assert run("jobs", "retry", str(job_id)).exit_code == 0
    run("worker", "--until-idle")
    assert db.execute("SELECT status, error FROM jobs").fetchone() == {"status": "done", "error": None}
    assert run("jobs", "retry", str(job_id)).exit_code == 1  # only failed jobs


def test_the_worker_knows_the_extraction_job(run):
    from scriptorium_server import settings

    assert "extraction" in admin.job_handlers(settings.load())


def test_clean_stamps_reports_without_apply(run, db, tmp_path):
    run("settings", "set", "data.folder", str(tmp_path))
    db.execute("INSERT INTO items (key, type, title, title_norm, provenance_kind)"
               " VALUES ('K1', 'journalArticle', 'T', 't', 'user_activity')")
    db.execute("INSERT INTO passages (item, idx, part, text) VALUES ('K1', 0, 'footnote',"
               " 'Downloaded from https://www.pnas.org by EXAMPLE UNIVERSITY on August 24, 2026')")
    db.commit()
    result = run("passages", "clean-stamps")
    assert result.exit_code == 0 and "1 would be deleted" in result.output
    assert db.execute("SELECT count(*) AS n FROM passages").fetchone()["n"] == 1


def test_a_rejected_donation_is_not_retried(run, db):
    job_id = jobs.enqueue(db, "extraction", {})
    db.execute("UPDATE jobs SET status = 'failed', error = 'Rejected: not kept: wrong paper'")
    db.commit()
    result = run("jobs", "retry", str(job_id))
    assert result.exit_code == 1 and "rejected for good" in result.output
    assert db.execute("SELECT status FROM jobs").fetchone()["status"] == "failed"


def test_only_the_host_command_makes_and_unmakes_an_admin(run, db):
    logins.member(db, "ada")
    db.commit()
    assert members.listing(db)[0]["admin"] is False
    result = run("members", "admin", "ada")
    assert result.exit_code == 0 and "is an admin" in result.output
    assert members.listing(db)[0]["admin"] is True and "admin" in run("members", "list").output
    assert "no longer an admin" in run("members", "admin", "ada", "--remove").output
    assert members.listing(db)[0]["admin"] is False
    assert run("members", "admin", "nobody").exit_code == 1
    run("members", "revoke", "ada")
    assert run("members", "admin", "ada").exit_code == 1  # a revoked member cannot be one

