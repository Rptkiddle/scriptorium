"""The MCP endpoint: an agent app connects to /mcp, is told where members
log in, and then uses the tools, each of which is one request to the API
as the member. An MCP client inside the test stands in for the agent app."""

import asyncio

import httpx2
import mcp.types as mt
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.utilities.asgi_transport import StreamingASGITransport, run_asgi_lifespan

import logins
from scriptorium_server import db as database, endpoint, members, notice, settings
from scriptorium_server.api import create_app
from scriptorium_server.embedding import FakeEmbedder, embed_pending_items
from scriptorium_server.items import admit

ADDRESS = "https://scriptorium.example.org"


@pytest.fixture
def world(db, empty_schema, tmp_path):
    for n, title in enumerate(("Echo chambers in news feeds", "Diverse exposure by design",
                               "A model of opinion dynamics")):
        admit(db, {"itemType": "journalArticle", "title": title, "DOI": f"10.1/{n}",
                   "date": "2024", "abstractNote": title + ", studied at length.",
                   "creators": [{"creatorType": "author", "lastName": "Lovelace",
                                 "firstName": "Ada"}]}, "surveillance")
    embed_pending_items(db, FakeEmbedder())
    db.commit()
    path = tmp_path / "s.toml"
    logins.switch_on(path)
    settings.set_value("web.address", ADDRESS, path)
    provider = logins.Provider()
    app = create_app(lambda: database.connect(*empty_schema), FakeEmbedder(), settings.load(path),
                     current=lambda: settings.load(path), login_fetch=provider.fetch)
    return type("World", (), {"app": app, "db": db, "provider": provider})


def as_member(world, sub, run, answer=None):
    """Run `run(client)` as an agent app of the member `sub`. `answer`
    (accept, decline) makes it an app that can show the notice's dialog and
    gives that answer; without it the app has no dialog."""
    async def handler(message, response_type, params, ctx):
        assert message == notice.DIALOG
        return ElicitResult(action=answer)

    async def main():
        transport = StreamableHttpTransport(
            url="http://testserver/mcp", auth=world.provider.token(sub),
            httpx_client_factory=lambda **kw: httpx2.AsyncClient(
                transport=StreamingASGITransport(world.app), **kw))
        async with run_asgi_lifespan(world.app):
            async with Client(transport, elicitation_handler=handler if answer else None,
                              client_info=mt.Implementation(name="test-app",
                                                            version="1.0")) as client:
                return await run(client)
    return asyncio.run(main())


def log(world):
    world.db.rollback()
    return world.db.execute("SELECT u.request, u.status, u.client_version, u.agent, m.subject"
                            " FROM usage_log u JOIN members m ON m.id = u.member"
                            " ORDER BY u.id").fetchall()


def test_without_a_login_the_app_is_told_where_members_log_in(world):
    anyone = TestClient(world.app)
    for headers in ({}, {"Authorization": "Bearer not-a-token"},
                    {"Authorization": f"Bearer {world.provider.token(aud=['another-api'])}"}):
        reply = anyone.post("/mcp", json={}, headers=headers)
        assert reply.status_code == 401
        assert reply.headers["www-authenticate"] == (
            f'Bearer resource_metadata="{ADDRESS}/.well-known/oauth-protected-resource/mcp", '
            'scope="openid offline_access"')
    for path in ("/.well-known/oauth-protected-resource/mcp",
                 "/.well-known/oauth-protected-resource"):
        assert anyone.get(path).json() == {
            "resource": f"{ADDRESS}/mcp", "authorization_servers": [logins.ISSUER],
            "scopes_supported": ["openid", "offline_access"], "bearer_methods_supported": ["header"], "resource_name": "Scriptorium"}
    assert log(world) == []


def test_a_member_sees_the_tools_and_an_admin_the_admin_menu_too(world):
    logins.member(world.db, "ada"), logins.member(world.db, "grace")
    members.set_admin(world.db, "ada")
    world.db.commit()

    async def names(client):
        return {tool.name for tool in await client.list_tools()}
    ada, grace = as_member(world, "ada", names), as_member(world, "grace", names)
    assert {"lookup", "list_items", "search_items", "search_passages", "item", "facets",
            "bibtex", "status", "collections", "collection", "collection_add",
            "collection_remove", "collection_edit", "history_record",
            "pdf_upload_progress", "bibtex_import", "pdf_upload", "export"} <= grace
    assert not [name for name in grace if name.startswith("admin_")]
    assert ada - grace == {"admin_overview", "admin_settings", "admin_members", "admin_venues",
                           "admin_runs", "admin_jobs"}


def test_a_tool_is_one_logged_request_to_the_api_as_the_member(world):
    logins.member(world.db, "ada")

    async def run(client):
        found = await client.call_tool("search_items", {"query": "echo chambers", "count": 2})
        total = await client.call_tool("list_items", {"count": 0})
        return found.data, total.data
    found, total = as_member(world, "ada", run)
    direct = TestClient(world.app, headers=world.provider.headers("ada")).post(
        "/v1/search/items", json={"query": "echo chambers", "count": 2}).json()
    assert found == direct and len(found["items"]) == 2 and total["total"] == 3
    rows = [r for r in log(world) if r["client_version"] == "mcp"]
    assert [(r["request"], r["status"], r["subject"]) for r in rows if r["request"] != "me"] == [
        ("search/items", 200, "ada"), ("items", 200, "ada")]
    assert {r["agent"] for r in rows} == {"test-app 1.0"}


def test_an_admin_tool_is_refused_to_a_member_who_calls_it_all_the_same(world):
    logins.member(world.db, "grace")

    async def run(client):
        await client.call_tool("admin_overview", {})
    with pytest.raises(ToolError, match="for the server's admins"):
        as_member(world, "grace", run)
    refused = [(r["request"], r["status"], r["subject"]) for r in log(world)
               if r["request"].startswith("admin/")]
    assert refused == [("admin/overview", 403, "grace")]


def test_the_notice_is_asked_in_the_apps_dialog_and_the_answer_recorded(world):
    async def run(client):
        return (await client.call_tool("list_items", {"count": 0})).data
    with pytest.raises(ToolError, match="did not accept"):
        as_member(world, "ada", run, answer="decline")
    world.db.rollback()
    assert world.db.execute("SELECT count(*) AS n FROM notice_acceptances").fetchone()["n"] == 0
    assert as_member(world, "ada", run, answer="accept") == {"total": 3, "items": []}
    world.db.rollback()
    (row,) = world.db.execute("SELECT m.subject, a.how FROM notice_acceptances a"
                              " JOIN members m ON m.id = a.member").fetchall()
    assert (row["subject"], row["how"]) == ("ada", "dialog")
    assert as_member(world, "ada", run) == {"total": 3, "items": []}  # not asked again


def test_an_app_without_a_dialog_gets_a_personal_link_for_the_member(world):
    async def run(client):
        return (await client.call_tool("list_items", {"count": 0})).data
    with pytest.raises(ToolError) as refused:
        as_member(world, "ada", run)
    message = str(refused.value)
    assert "only the user can accept" in message and f"{ADDRESS}/notice/" in message
    link = message.split(f"{ADDRESS}", 1)[1].split()[0]
    assert TestClient(world.app).post(link).status_code == 200  # the member, in a browser
    assert as_member(world, "ada", run) == {"total": 3, "items": []}
    assert "/notice/" not in str(world.db.execute("SELECT reply FROM usage_log").fetchall())


def test_a_reply_too_long_is_cut_to_its_first_rows_and_says_so():
    reply = {"total": 500, "items": [{"key": f"K{n}", "title": "t" * 90} for n in range(500)]}
    cut = endpoint.fit(reply, "items", budget=2_000)
    assert cut["total"] == 500 and cut["returned"] == 500 and 0 < cut["shown"] < 500
    assert cut["items"] == reply["items"][:cut["shown"]] and "first" in cut["note"]
    assert endpoint.fit({"total": 1, "items": [{"key": "K"}]}, "items") == {
        "total": 1, "items": [{"key": "K"}]}
