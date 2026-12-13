"""Exchange by file: a member's .bib file in, a collection out as a file,
and PDFs sent to an address the server hands out."""

import pytest
from fastapi.testclient import TestClient

import logins
from scriptorium_server import db as database, exchange, settings
from scriptorium_server.api import create_app
from scriptorium_server.embedding import FakeEmbedder
from scriptorium_server.items import admit

ADDRESS = "https://scriptorium.example.org"
BIB = r"""
@comment{made by a reference manager}
@string{pnas = "Proceedings of the National Academy of Sciences"}

@article{chu2021,
  title = {Slowed canonical progress in {large} fields of science},
  author = {Chu, Johan S. G. and Evans, James A.},
  journal = pnas,
  year = 2021,
  doi = {10.1000/held},
}
@article{new2024, title = "A paper the registry knows", doi = "https://doi.org/10.1000/NEW"}
@misc{pre2025, title = {A preprint}, eprint = {2501.01234}, archivePrefix = {arXiv}}
@book{nodoi, title = {A book without an identifier}, publisher = {Somewhere}}
@article{gone, title = {Unknown to the registry}, doi = {10.1000/unknown}}
"""


def record(title, doi):
    return {"itemType": "journalArticle", "title": title, "DOI": doi, "date": "2021",
            "creators": [{"creatorType": "author", "lastName": "Chu", "firstName": "Johan"}]}


class Registry:
    """Stands in for Crossref and DataCite: knows one DOI and one arXiv ID."""

    def __call__(self, kind, value):
        if (kind, value) == ("doi", "10.1000/new"):
            return record("A paper the registry knows", "10.1000/new"), None
        if kind == "arxiv" and value == "2501.01234":
            return {"itemType": "preprint", "title": "A preprint", "date": "2025",
                    "archiveID": "arXiv:2501.01234", "DOI": "10.48550/arXiv.2501.01234",
                    "creators": [{"creatorType": "author", "lastName": "Evans"}]}, None
        return None


@pytest.fixture
def world(db, empty_schema, tmp_path):
    held, _ = admit(db, record("Slowed canonical progress in large fields of science",
                               "10.1000/held"), "surveillance")
    path = tmp_path / "s.toml"
    logins.switch_on(path)
    settings.set_value("web.address", ADDRESS, path)
    settings.set_value("data.folder", str(tmp_path / "data"), path)
    provider = logins.Provider()
    for name in ("ada", "grace"):
        logins.member(db, name)
    app = create_app(lambda: database.connect(*empty_schema), FakeEmbedder(), settings.load(path),
                     Registry(), current=lambda: settings.load(path), login_fetch=provider.fetch)
    return type("World", (), {"ada": TestClient(app, headers=provider.headers("ada")),
                              "grace": TestClient(app, headers=provider.headers("grace")),
                              "anyone": TestClient(app), "db": db, "held": held, "path": path})


def test_a_bib_file_is_read_for_its_entries_and_their_identifiers():
    read = exchange.entries(BIB)
    assert [e["key"] for e in read] == ["chu2021", "new2024", "pre2025", "nodoi", "gone"]
    assert read[0]["fields"]["title"] == "Slowed canonical progress in large fields of science"
    assert read[0]["fields"]["journal"] == "pnas" and read[0]["fields"]["year"] == "2021"
    assert [exchange.identifier(e["fields"]) for e in read] == [
        "10.1000/held", "https://doi.org/10.1000/NEW", "arXiv:2501.01234", None, "10.1000/unknown"]


def test_importing_a_bib_file_adds_what_the_registry_knows_and_reports_the_rest(world):
    reply = world.ada.post("/v1/bibtex/import", json={"text": BIB, "collection": "From my file"})
    assert reply.status_code == 200, reply.text
    got = reply.json()
    assert got["entries"] == 5 and len(got["found"]) == 3 and got["found"][0] == world.held
    assert got["added"] == 2  # the one held already is found, not added again
    assert [n["entry"] for n in got["not_found"]] == ["gone"]
    assert got["without_identifier"] == [{"entry": "nodoi",
                                          "title": "A book without an identifier"}]
    assert got["collection"]["name"] == "From my file" and got["collection"]["item_count"] == 3
    world.db.rollback()
    kinds = world.db.execute("SELECT provenance_kind, count(*) AS n FROM items GROUP BY 1"
                             " ORDER BY 1").fetchall()
    assert {r["provenance_kind"]: r["n"] for r in kinds} == {"user_activity": 2, "surveillance": 1}
    logged = world.db.execute("SELECT inputs FROM usage_log WHERE request = 'bibtex/import'"
                              ).fetchone()["inputs"]
    assert logged == {"characters": len(BIB), "collection": "From my file"}  # not the file


def test_a_file_with_no_entries_or_too_many_is_refused(world):
    assert world.ada.post("/v1/bibtex/import", json={"text": "not a bib file"}).status_code == 400
    settings.set_value("limits.per_request", 3, world.path)
    reply = world.ada.post("/v1/bibtex/import", json={"text": BIB})
    assert reply.status_code == 400 and "in parts" in reply.json()["error"]


def test_a_collection_is_fetched_as_a_file_by_a_link_that_runs_out(world):
    world.ada.post("/v1/bibtex/import", json={"text": BIB, "collection": "From my file"})
    asked = world.ada.post("/v1/export/link", json={"collection": "From my file"}).json()
    assert asked["link"].startswith(f"{ADDRESS}/export/") and asked["minutes"] == 15
    path = asked["link"].removeprefix(ADDRESS)
    file = world.anyone.get(path)  # a browser, or the agent: no login travels with it
    assert file.status_code == 200 and file.text.count("@") == 3
    assert 'filename="from-my-file.bib"' in file.headers["content-disposition"]
    assert "10.1000/held" in file.text
    table = world.ada.post("/v1/export/link", json={"collection": "From my file",
                                                    "format": "csv"}).json()["link"]
    rows = world.anyone.get(table.removeprefix(ADDRESS)).text.splitlines()
    assert rows[0] == "rank,key,citation_key,title,authors,year,venue,doi" and len(rows) == 4
    for _ in range(2):
        assert world.anyone.get(path).status_code == 200
    assert world.anyone.get(path).status_code == 410  # three uses, then no more
    assert world.grace.post("/v1/export/link", json={"collection": "From my file"}
                            ).status_code == 404  # another member's collection
    assert world.ada.post("/v1/export/link", json={"collection": "From my file",
                                                   "format": "docx"}).status_code == 400
    assert "/export/" not in str(world.db.execute("SELECT reply FROM usage_log").fetchall())


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def test_pdfs_are_sent_to_an_address_that_acts_for_the_member_and_runs_out(world):
    asked = world.ada.post("/v1/upload/link", json={"files": 2}).json()
    assert asked["address"].startswith(f"{ADDRESS}/upload/") and asked["files"] == 2
    path = asked["address"].removeprefix(ADDRESS)
    first = world.anyone.post(path, content=PDF, params={"identifier": "10.1000/held"})
    assert first.status_code == 200 and first.json()["status"] == "waiting"
    assert world.anyone.post(path, content=b"not a pdf").status_code == 400
    assert world.anyone.post(path, content=PDF).status_code == 410  # two files, both used
    assert world.anyone.post("/upload/not-an-address", content=PDF).status_code == 410
    world.db.rollback()
    jobs = world.db.execute("SELECT m.subject, j.payload FROM jobs j JOIN members m"
                            " ON m.id = j.member").fetchall()
    assert [(j["subject"], j["payload"]["identifier"]) for j in jobs] == [("ada", "10.1000/held")]
    mine = world.ada.get("/v1/pdf_uploads").json()
    assert mine["total"] == 1 and world.grace.get("/v1/pdf_uploads").json()["total"] == 0
    logged = world.db.execute("SELECT request, status, inputs FROM usage_log"
                              " WHERE request = 'reproductions/pdf_upload' ORDER BY id").fetchall()
    assert [r["status"] for r in logged] == [200, 400]
    assert logged[0]["inputs"]["bytes"] == len(PDF) and "/upload/" not in str(logged)


def test_uploads_stop_at_the_daily_number_and_when_switched_off(world):
    settings.set_value("limits.uploads_per_day", 1, world.path)
    asked = world.ada.post("/v1/upload/link", json={"files": 20}).json()
    assert asked["files"] == 1  # no more than the member may still send today
    assert world.anyone.post(asked["address"].removeprefix(ADDRESS), content=PDF).status_code == 200
    refused = world.ada.post("/v1/upload/link", json={})
    assert refused.status_code == 429 and "a day" in refused.json()["error"]
    settings.set_value("reproductions.upload", "off", world.path)
    assert world.grace.post("/v1/upload/link", json={}).status_code == 403
