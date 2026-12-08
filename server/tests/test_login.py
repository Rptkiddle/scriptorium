"""Login through a provider: which tokens the server accepts, and how a
login becomes a member. A stand-in provider signs the tokens with a key of
its own, so no test reaches a real one."""

import json
import time

import pytest
from fastapi.testclient import TestClient

import logins
from logins import CLIENT, ISSUER, Provider
from scriptorium_server import db as database, login, members, notice, settings
from scriptorium_server.api import create_app
from scriptorium_server.embedding import FakeEmbedder


@pytest.fixture
def provider():
    return Provider()


@pytest.fixture
def verifier(provider):
    return login.Verifier(ISSUER, CLIENT, "scriptorium-api", fetch=provider.fetch)


def test_a_token_of_the_provider_for_this_server_is_accepted(verifier, provider):
    assert verifier.claims(provider.token())["sub"] == "person-1"


@pytest.mark.parametrize("changed, why", [
    ({"aud": ["another-api"]}, "not meant for this server"),
    ({"azp": "another-client"}, "an application this server does not accept"),
    ({"exp": int(time.time()) - 10}, "expired"),
    ({"iss": "https://auth.test/realms/other"}, "another login provider"),
    ({"sub": None}, "does not pass the check"),
])
def test_a_token_that_fails_one_check_is_refused(verifier, provider, changed, why):
    with pytest.raises(login.Invalid, match=why):
        verifier.claims(provider.token(**changed))


def test_a_token_signed_by_someone_else_is_refused(verifier):
    with pytest.raises(login.Invalid, match="does not pass the check"):
        verifier.claims(Provider().token())  # the same key name, another key


def test_text_that_is_no_token_is_refused(verifier):
    with pytest.raises(login.Invalid, match="not a login token"):
        verifier.claims("not-a-token")


def test_the_keys_are_read_once_and_again_for_a_new_key_at_most_once_a_minute(provider):
    now = [0.0]
    v = login.Verifier(ISSUER, CLIENT, "scriptorium-api", fetch=provider.fetch,
                       clock=lambda: now[0])
    v.claims(provider.token())
    v.claims(provider.token())
    assert provider.fetches == 2  # the provider's description and its keys, once
    newer = Provider(kid="k2")
    with pytest.raises(login.Invalid, match="does not list"):
        v.claims(newer.token())  # within the minute: not read again
    assert provider.fetches == 2
    provider.kid, provider.private = "k2", newer.private  # the provider changed its key
    now[0] = 61.0
    assert v.claims(newer.token())["sub"] == "person-1"
    assert provider.fetches == 4


def test_a_provider_that_cannot_be_reached_refuses_the_token():
    def down(address):
        raise OSError("no route")
    v = login.Verifier(ISSUER, CLIENT, "scriptorium-api", fetch=down)
    with pytest.raises(login.Invalid, match="cannot be read"):
        v.claims(Provider().token())


def test_several_clients_can_be_accepted(provider):
    v = login.Verifier(ISSUER, "one-app, another-app  third-app", "scriptorium-api",
                       fetch=provider.fetch)
    assert v.clients == ("one-app", "another-app", "third-app")
    assert v.claims(provider.token(azp="another-app"))["sub"] == "person-1"
    with pytest.raises(login.Invalid, match="does not accept"):
        v.claims(provider.token(azp=CLIENT))


# -- through the API ------------------------------------------------------------


@pytest.fixture
def world(db, empty_schema, tmp_path, provider):
    path = tmp_path / "s.toml"
    logins.switch_on(path)
    app = create_app(lambda: database.connect(*empty_schema), FakeEmbedder(), settings.load(path),
                     current=lambda: settings.load(path), login_fetch=provider.fetch)
    return type("World", (), {"client": TestClient(app), "db": db, "path": path,
                              "provider": provider})


def bearer(value, **more):
    return {"Authorization": f"Bearer {value}", **more}


def rows(world):
    world.db.rollback()
    return world.db.execute("SELECT id, name, issuer, subject, revoked_at FROM members"
                            " ORDER BY id").fetchall()


def test_a_server_without_a_provider_says_so_and_takes_no_tokens(world):
    settings.set_value("login.issuer", "", world.path)
    reply = world.client.get("/v1/health", headers=bearer(world.provider.token()))
    assert reply.status_code == 503 and "no login provider" in reply.json()["error"]
    assert rows(world) == []


def agree(world, headers):
    """Accept the notice as the member these headers log in (a first
    request makes the member)."""
    reply = world.client.post("/v1/notice/accept", json={"notice": notice.text_id()},
                              headers=headers)
    assert reply.status_code == 200


def member_of(world, headers):
    """The member a request with these headers is served as (by name)."""
    agree(world, headers)
    assert world.client.get("/v1/health", headers=headers).status_code == 200
    world.db.rollback()
    return world.db.execute(
        f"SELECT {members.SHOWN} AS name FROM members WHERE id ="
        " (SELECT member FROM usage_log ORDER BY id DESC LIMIT 1)").fetchone()["name"]


def test_a_first_login_makes_a_member_named_by_the_identifier_and_nothing_about_the_person(world):
    token = world.provider.token("person-7")
    assert member_of(world, bearer(token)) == member_of(world, bearer(token)) == "person-7"
    (made,) = rows(world)
    assert (made["name"], made["issuer"], made["subject"]) == (None, ISSUER, "person-7")
    stored = json.dumps(rows(world), default=str) + json.dumps(
        world.db.execute("SELECT * FROM usage_log").fetchall(), default=str)
    assert "Lovelace" not in stored and "ada@example.org" not in stored


def test_two_people_are_two_members(world):
    assert member_of(world, bearer(world.provider.token("a"))) == "a"
    assert member_of(world, bearer(world.provider.token("b"))) == "b"
    assert len(rows(world)) == 2


def test_an_api_key_of_before_is_no_longer_a_way_in(world):
    world.db.execute("INSERT INTO members (name) VALUES ('ada')")  # a row made with a key, before
    world.db.commit()
    for headers in (bearer("scr_the_key_ada_once_had"),
                    bearer(world.provider.token("person-1"),
                           **{"X-Scriptorium-Key": "scr_the_key_ada_once_had"})):
        world.client.get("/v1/health", headers=headers)
    # the key opens nothing, and a login beside it is a member of its own, not ada
    assert [(r["name"], r["subject"]) for r in rows(world)] == [("ada", None), (None, "person-1")]


def test_a_refused_token_makes_no_member(world):
    reply = world.client.get("/v1/health", headers=bearer(world.provider.token(aud=["other"])))
    assert reply.status_code == 401 and "not meant for this server" in reply.json()["error"]
    other_app = world.client.get("/v1/health",
                                 headers=bearer(world.provider.token(azp="some-other-app")))
    assert other_app.status_code == 401 and "does not accept" in other_app.json()["error"]
    assert rows(world) == []


def test_a_revoked_member_is_refused_at_login(world):
    token = world.provider.token("person-7")
    world.client.get("/v1/health", headers=bearer(token))
    assert members.revoke(world.db, "person-7")
    world.db.commit()
    reply = world.client.get("/v1/health", headers=bearer(token))
    assert reply.status_code == 403 and "revoked" in reply.json()["error"]


def test_the_accepted_client_follows_the_setting_at_once(world):
    token = world.provider.token("person-7", azp="a-new-app")
    assert world.client.get("/v1/notice", headers=bearer(token)).status_code == 401
    settings.set_value("login.client_id", f"{CLIENT} a-new-app", world.path)
    assert world.client.get("/v1/notice", headers=bearer(token)).status_code == 200
    assert world.client.get("/v1/notice",
                            headers=bearer(world.provider.token("person-8"))).status_code == 200


def test_a_member_is_named_by_the_logins_identifier_or_by_the_name_of_an_old_row(world):
    world.db.execute("INSERT INTO members (name) VALUES ('ada')")  # a row of before logins
    world.db.commit()
    world.client.get("/v1/notice", headers=bearer(world.provider.token("person-7")))
    world.db.rollback()
    assert [r["name"] for r in members.listing(world.db)] == ["ada", "person-7"]
    assert members.find(world.db, "ada")["id"] == 1
    assert members.find(world.db, "person-7")["id"] == 2
    assert members.set_admin(world.db, "person-7")
    world.db.commit()
    agree(world, bearer(world.provider.token("person-7")))
    assert world.client.get("/v1/health", headers=bearer(world.provider.token("person-7"))
                            ).json()["admin"] is True
