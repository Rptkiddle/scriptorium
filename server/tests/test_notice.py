"""The notice: the server answers a member only after they have accepted
the current text, and keeps who accepted what, when and how."""

import re

import pytest
from fastapi.testclient import TestClient

import logins
from scriptorium_server import db as database, links, notice, settings
from scriptorium_server.api import create_app
from scriptorium_server.embedding import FakeEmbedder


@pytest.fixture
def world(db, empty_schema, tmp_path):
    path = tmp_path / "s.toml"
    logins.switch_on(path)
    settings.set_value("web.address", "https://scriptorium.example.org", path)
    provider = logins.Provider()
    app = create_app(lambda: database.connect(*empty_schema), FakeEmbedder(), settings.load(path),
                     current=lambda: settings.load(path), login_fetch=provider.fetch)
    return type("World", (), {"ada": TestClient(app, headers=provider.headers("ada")),
                              "grace": TestClient(app, headers=provider.headers("grace")),
                              "anyone": TestClient(app), "db": db})


def acceptances(world):
    world.db.rollback()
    return world.db.execute("SELECT m.subject, a.notice, a.how FROM notice_acceptances a"
                            " JOIN members m ON m.id = a.member ORDER BY a.accepted_at").fetchall()


def test_nothing_is_answered_before_the_notice_is_accepted(world):
    for reply in (world.ada.get("/v1/health"), world.ada.post("/v1/items", json={"count": 0}),
                  world.ada.post("/v1/collections/list", json={})):
        assert reply.status_code == 428 and "accepted its notice" in reply.json()["error"]
    shown = world.ada.get("/v1/notice").json()
    assert shown["accepted"] is False and shown["notice"] == notice.text_id()
    assert shown["dialog"] == notice.DIALOG and shown["text"] == notice.NOTICE


def test_accepting_in_the_apps_dialog_is_recorded_once_and_opens_the_server(world):
    reply = world.ada.post("/v1/notice/accept", json={"notice": notice.text_id()})
    assert reply.json() == {"accepted": True, "notice": notice.text_id()}
    world.ada.post("/v1/notice/accept", json={"notice": notice.text_id()})  # again: no second row
    assert [dict(r) for r in acceptances(world)] == [
        {"subject": "ada", "notice": notice.text_id(), "how": "dialog"}]
    assert world.ada.get("/v1/health").status_code == 200
    assert world.ada.get("/v1/notice").json()["accepted"] is True
    assert world.grace.get("/v1/health").status_code == 428  # each member for themselves


def test_an_answer_to_an_older_text_is_refused(world):
    reply = world.ada.post("/v1/notice/accept", json={"notice": "an-older-text"})
    assert reply.status_code == 400 and "has changed" in reply.json()["error"]
    assert acceptances(world) == []


def test_a_changed_notice_text_asks_everyone_again(world, monkeypatch):
    world.ada.post("/v1/notice/accept", json={"notice": notice.text_id()})
    assert world.ada.get("/v1/health").status_code == 200
    monkeypatch.setattr(notice, "NOTICE", notice.NOTICE + "\nOne more line.")
    assert world.ada.get("/v1/health").status_code == 428
    assert world.ada.get("/v1/notice").json()["accepted"] is False


def link_of(world, client):
    reply = client.post("/v1/notice/link").json()
    assert reply["minutes"] == 15
    assert reply["link"].startswith("https://scriptorium.example.org/notice/")
    return reply["link"].removeprefix("https://scriptorium.example.org")


def test_a_personal_link_shows_the_notice_and_its_button_records_the_acceptance(world):
    path = link_of(world, world.ada)
    page = world.anyone.get(path)  # opened in a browser: no login travels with it
    assert page.status_code == 200 and "never transmitted to Scriptorium" in page.text
    assert f'action="{path}"' in page.text and "Accept" in page.text
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["cache-control"] == "no-store"
    assert acceptances(world) == []  # looking is not accepting
    done = world.anyone.post(path)
    assert done.status_code == 200 and "recorded" in done.text
    assert [dict(r) for r in acceptances(world)] == [
        {"subject": "ada", "notice": notice.text_id(), "how": "link"}]
    assert world.ada.get("/v1/health").status_code == 200
    assert world.grace.get("/v1/health").status_code == 428


def test_a_link_works_once_and_an_unknown_or_old_one_not_at_all(world):
    path = link_of(world, world.ada)
    assert world.anyone.post(path).status_code == 200
    for reply in (world.anyone.post(path), world.anyone.get(path),
                  world.anyone.get("/notice/not-a-link"), world.anyone.post("/notice/not-a-link")):
        assert reply.status_code == 410 and "no longer valid" in reply.text
    late = link_of(world, world.grace)
    world.db.execute("UPDATE links SET expires_at = now() - interval '1 minute'")
    world.db.commit()
    assert world.anyone.post(late).status_code == 410
    assert [r["subject"] for r in acceptances(world)] == ["ada"]


def test_a_link_for_an_older_text_is_no_longer_valid(world, monkeypatch):
    path = link_of(world, world.ada)
    monkeypatch.setattr(notice, "NOTICE", notice.NOTICE + "\nOne more line.")
    assert world.anyone.post(path).status_code == 410 and acceptances(world) == []


def test_neither_the_database_nor_the_usage_log_holds_a_link(world):
    path = link_of(world, world.ada)
    secret = path.rsplit("/", 1)[1]
    world.db.rollback()
    stored = str(world.db.execute("SELECT * FROM links").fetchall()) + str(
        world.db.execute("SELECT * FROM usage_log").fetchall())
    assert secret not in stored and "not kept in the log" in stored
    assert re.fullmatch(r"[0-9a-f]{64}", world.db.execute(
        "SELECT token_hash FROM links").fetchone()["token_hash"])


def test_a_link_can_be_made_for_several_uses_and_only_for_its_own_kind(world):
    member = logins.member(world.db, "ada", agreed=False)
    token = links.make(world.db, "upload", member, {"n": 1}, minutes=5, uses=2)
    assert links.find(world.db, "notice", token) is None  # another kind of link
    assert links.use(world.db, "upload", token)["payload"] == {"n": 1}
    assert links.use(world.db, "upload", token)["member"] == member
    assert links.use(world.db, "upload", token) is None
