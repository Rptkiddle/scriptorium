"""Files through the API: uploading replies at once and is processed by the
worker; a member sees only their own pdf_uploads; a held PDF downloads as the
same bytes; the list of held PDFs; uploaded text becomes searchable. No PDF
ever enters the usage log."""

import json

import pikepdf
import pytest

import logins
from fastapi.testclient import TestClient

from scriptorium_server import db as database, jobs, members, settings
from scriptorium_server.api import create_app
from scriptorium_server.embedding import FakeEmbedder
from scriptorium_server.reproduction_store import ReproductionStore
from scriptorium_server.extraction import Context, process
from scriptorium_server.items import admit
from scriptorium_server.tei import TeiStore

TITLE = "Echo chambers in online news: a review"
RECORD = {"itemType": "journalArticle", "title": TITLE, "DOI": "10.1000/abc", "date": "2025",
          "creators": [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}]}
TEXT = ("the quick model of the network shows how the group and its members act in the world"
        " of zebra crossings and their many uses")
TEI = ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>'
       f'<title level="a" type="main">{TITLE}</title></titleStmt></fileDesc></teiHeader><text>'
       f'<body><div><p><s coords="1,1,1,1,1">{TEXT}</s></p></div></body><back/></text></TEI>').encode()


class FakeGrobid:
    def version(self):
        return "test"

    def parse(self, pdf):
        return 200, TEI


def pdf_bytes(note="a") -> bytes:
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(100, 100))
    pdf.docinfo["/Title"] = note
    from io import BytesIO
    out = BytesIO()
    pdf.save(out)
    return out.getvalue()


@pytest.fixture
def world(db, empty_schema, tmp_path):
    key, _ = admit(db, RECORD, "surveillance")
    provider = logins.Provider()
    ada, grace = "ada", "grace"
    for name in (ada, grace):
        logins.member(db, name)
    db.commit()
    path = tmp_path / "s.toml"
    settings.set_value("data.folder", str(tmp_path / "data"), path)
    settings.set_value("limits.upload_megabytes", 1, path)
    logins.switch_on(path)
    app = create_app(lambda: database.connect(*empty_schema), FakeEmbedder(), settings.load(path),
                     current=lambda: settings.load(path), login_fetch=provider.fetch)

    def client(name):
        return TestClient(app, headers=provider.headers(name))

    ctx = Context(grobid=FakeGrobid(), tei=TeiStore(tmp_path / "data" / "tei"),
                  reproductions=ReproductionStore(tmp_path / "data"), embedder=FakeEmbedder())

    def work():
        jobs.run_worker(db, tmp_path / "data" / "runs",
                        {"extraction": lambda conn, job: process(conn, job, ctx)}, until_idle=True)

    return type("World", (), {"ada": client(ada), "grace": client(grace), "db": db, "key": key,
                              "settings_path": path,
                              "work": staticmethod(work), "store": ctx.reproductions})


def pdf_upload(client, data, **params):
    return client.post("/v1/reproductions", content=data, params=params,
                       headers={"Content-Type": "application/pdf"})


def last_log(db):
    return db.execute("SELECT request, inputs, reply FROM usage_log ORDER BY id DESC LIMIT 1").fetchone()


def test_upload_replies_before_processing(world):
    data = pdf_bytes()
    reply = pdf_upload(world.ada, data, identifier="https://doi.org/10.1000/ABC")
    assert reply.status_code == 200 and reply.json()["status"] == "waiting"
    job = world.db.execute("SELECT status, payload FROM jobs").fetchone()
    assert job["status"] == "waiting" and job["payload"]["identifier"] == "10.1000/abc"
    logged = last_log(world.db)
    assert logged["inputs"]["bytes"] == len(data) and len(logged["inputs"]["sha256"]) == 64
    assert "%PDF" not in json.dumps(logged["inputs"]) + json.dumps(logged["reply"])


def test_upload_refuses_what_is_not_a_pdf_or_too_large(world):
    assert pdf_upload(world.ada, b"hello").status_code == 400
    too_big = b"%PDF-" + b"0" * (1024 * 1024 + 10)
    refused = pdf_upload(world.ada, too_big, identifier="10.1000/abc")
    assert refused.status_code == 413 and "1 MB" in refused.json()["error"]
    assert pdf_upload(world.ada, pdf_bytes(), identifier="not an id").status_code == 400
    assert world.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0


def test_progress_shows_only_own_donations(world):
    pdf_upload(world.ada, pdf_bytes("a"), identifier="10.1000/abc")
    pdf_upload(world.grace, pdf_bytes("g"), item=world.key)
    world.work()
    mine = world.ada.get("/v1/pdf_uploads").json()
    assert mine["total"] == 1
    (only,) = mine["uploads"]
    assert only["state"] == "stored" and only["item"] == world.key and only["identifier"] == "10.1000/abc"
    theirs = world.grace.get("/v1/pdf_uploads").json()["uploads"]
    assert [d["state"] for d in theirs] == ["already held"]  # ada's PDF was stored first
    assert "ada" not in json.dumps(theirs) and "grace" not in json.dumps(mine)


def test_a_rejected_donation_shows_its_reason(world):
    admit(world.db, {**RECORD, "title": "A different paper altogether", "DOI": "10.1000/zzz"}, "surveillance")
    world.db.commit()
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/zzz")
    world.work()
    (d,) = world.ada.get("/v1/pdf_uploads").json()["uploads"]
    assert d["state"] == "rejected" and "not kept" in d["result"] and "title" in d["result"]


def test_download_saves_the_same_bytes(world):
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    sha = world.db.execute("SELECT sha256 FROM reproductions").fetchone()["sha256"]
    reply = world.ada.get(f"/v1/reproductions/{world.key}")
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/pdf"
    assert reply.content == world.store.path(sha).read_bytes()
    assert reply.headers["x-scriptorium-sha256"] == sha
    assert last_log(world.db)["reply"] == {"key": world.key, "sha256": sha,
                                           "bytes": len(reply.content)}


def test_download_of_an_item_without_a_pdf_says_so(world):
    world.db.execute("UPDATE items SET has_extractions = true")
    world.db.commit()
    reply = world.ada.get(f"/v1/reproductions/{world.key}")
    assert reply.status_code == 404 and "has not been donated yet" in reply.json()["error"]
    assert world.ada.get("/v1/reproductions/NOSUCHKEY").status_code == 404


def test_held_lists_pdfs_and_the_log_keeps_only_the_count(world):
    assert world.ada.get("/v1/reproductions/held").json() == {"count": 0, "items": []}
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    held = world.ada.get("/v1/reproductions/held").json()
    assert held["count"] == 1 and held["items"][0]["doi"] == "10.1000/abc"
    assert len(held["items"][0]["md5"]) == 1
    assert last_log(world.db)["reply"] == {"count": 1}


def test_passage_search_finds_donated_text(world):
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    found = world.ada.post("/v1/search/passages", json={"query": "zebra crossings"}).json()
    assert found["passages"] and found["passages"][0]["item"] == world.key


# --- who may read extractions (access.py) --------------------------------------

SEARCH = {"query": "zebra crossings"}


def open_licence(world, licence="cc-by"):
    world.db.execute("INSERT INTO item_licences (item, licence) VALUES (%s, %s) ON CONFLICT (item)"
                     " DO UPDATE SET licence = EXCLUDED.licence", (world.key, licence))
    world.db.commit()


def test_a_closed_full_text_is_read_only_by_the_member_who_uploaded_it(world):
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    assert world.ada.post("/v1/search/passages", json=SEARCH).json()["passages"]
    assert world.grace.post("/v1/search/passages", json=SEARCH).json() == {"passages": []}
    mine = world.ada.get(f"/v1/items/{world.key}").json()
    assert mine["extractions"] == "yours" and mine["has_extractions"] is True and mine["passages"] > 0
    theirs = world.grace.get(f"/v1/items/{world.key}").json()
    assert theirs["extractions"] == "closed" and theirs["has_extractions"] is False
    assert theirs["passages"] == 0 and theirs["reproduction_held"] is True and theirs["licence"] is None

    def total(client):
        return client.post("/v1/items", json={"filters": {"has_extractions": True},
                                              "count": 0}).json()["total"]
    assert total(world.ada) == 1 and total(world.grace) == 0
    facet = world.grace.post("/v1/facets", json={"field": "has_extractions"}).json()["values"]
    assert facet == [{"value": "false", "items": 1}]
    listed = world.grace.post("/v1/items", json={"fields": ["key", "has_extractions"]}).json()["items"]
    assert listed == [{"key": world.key, "has_extractions": False}]
    refused = world.grace.get(f"/v1/reproductions/{world.key}")
    assert refused.status_code == 403 and "no open licence" in refused.json()["error"]


def test_an_open_licence_opens_a_full_text_to_every_member(world):
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    open_licence(world, "cc-by-nc-nd")
    assert world.grace.post("/v1/search/passages", json=SEARCH).json()["passages"]
    seen = world.grace.get(f"/v1/items/{world.key}").json()
    assert seen["extractions"] == "open" and seen["licence"] == "cc-by-nc-nd" and seen["passages"] > 0
    assert world.grace.get(f"/v1/reproductions/{world.key}").status_code == 200
    open_licence(world, "other-oa")  # names no licence: closed
    assert world.grace.post("/v1/search/passages", json=SEARCH).json() == {"passages": []}
    assert world.grace.get(f"/v1/reproductions/{world.key}").status_code == 403


def test_uploading_a_pdf_of_a_held_paper_earns_access_to_its_extractions(world):
    data = pdf_bytes("a")
    pdf_upload(world.ada, data, identifier="10.1000/abc")
    world.work()
    pdf_upload(world.grace, data, identifier="10.1000/abc")  # the very file that is stored
    world.work()
    mine = world.grace.get("/v1/pdf_uploads").json()["uploads"][0]
    assert mine["state"] == "already held" and "can now read its extractions" in mine["result"]
    assert world.grace.post("/v1/search/passages", json=SEARCH).json()["passages"]
    assert world.grace.get(f"/v1/items/{world.key}").json()["extractions"] == "yours"
    assert world.db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 1
    hows = world.db.execute("SELECT how FROM extraction_access ORDER BY granted_at").fetchall()
    assert [r["how"] for r in hows] == ["upload", "repeat upload"]


def test_nothing_is_received_or_served_without_a_key(world, tmp_path):
    anonymous = TestClient(world.ada.app)
    assert pdf_upload(anonymous, pdf_bytes(), identifier="10.1000/abc").status_code == 401
    for path in ("/v1/reproductions/held", "/v1/pdf_uploads", f"/v1/reproductions/{world.key}"):
        assert anonymous.get(path).status_code == 401
    assert not (tmp_path / "data" / "holding").exists()
    assert world.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0


def test_a_declared_size_over_the_limit_is_refused_unread(world):
    reply = world.ada.post("/v1/reproductions", content=b"%PDF-", params={"identifier": "10.1000/abc"},
                           headers={"Content-Type": "application/pdf",
                                    "Content-Length": str(50 * 1024 * 1024)})
    assert reply.status_code == 413
    assert "sha256" not in last_log(world.db)["inputs"]  # the body was never read


def test_a_pdf_without_a_doi_is_matched_by_its_title(world):
    pdf_upload(world.ada, pdf_bytes())  # no identifier; the fake GROBID reads no DOI, only the title
    world.work()
    (d,) = world.ada.get("/v1/pdf_uploads").json()["uploads"]
    assert d["state"] == "stored" and d["item"] == world.key


def test_a_failed_donation_tells_the_member_plainly(world):
    world.db.execute("INSERT INTO jobs (kind, payload, member, status, error) SELECT 'extraction',"
                     " '{}', id, 'failed', 'GrobidUnavailable: GROBID at http://grobid:8070 did not"
                     " answer' FROM members WHERE subject = 'ada'")
    world.db.commit()
    (d,) = world.ada.get("/v1/pdf_uploads").json()["uploads"]
    assert d["state"] == "failed" and "grobid:8070" not in d["result"]
    assert "administrator can run it again" in d["result"]


def test_pdf_upload_can_be_switched_off_and_on_while_the_server_runs(world):
    settings.set_value("reproductions.upload", "off", world.settings_path)
    refused = pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    assert refused.status_code == 403 and "does not accept donated PDFs" in refused.json()["error"]
    assert world.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    assert world.ada.get("/v1/health").json()["pdf_upload"] is False
    settings.set_value("reproductions.upload", "on", world.settings_path)
    assert pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc").status_code == 200
    assert world.ada.get("/v1/health").json()["pdf_upload"] is True


def test_pdf_download_can_be_switched_off_and_full_text_search_goes_on(world):
    pdf_upload(world.ada, pdf_bytes(), identifier="10.1000/abc")
    world.work()
    settings.set_value("reproductions.download", "off", world.settings_path)
    refused = world.grace.get(f"/v1/reproductions/{world.key}")
    assert refused.status_code == 403 and "does not hand out PDFs" in refused.json()["error"]
    assert world.grace.get("/v1/health").json()["pdf_download"] is False
    found = world.ada.post("/v1/search/passages", json={"query": "anything"})
    assert found.status_code == 200 and found.json()["passages"]  # the text stays searchable
    assert world.grace.get("/v1/reproductions/held").json()["count"] == 1  # and uploads can still compare
    settings.set_value("reproductions.download", "on", world.settings_path)
    assert world.ada.get(f"/v1/reproductions/{world.key}").status_code == 200

