"""Acquisition: which copy an item keeps, the conduct toward outside hosts,
the two sources with a fake session, the weekly run and the loading of
prepared texts. No request leaves the tests."""

import datetime
import gzip
import io
import json

import pytest
import requests

from scriptorium_server import acquisition, extractions
from scriptorium_server import items as collection
from scriptorium_server.passages import Passage
from scriptorium_server.sources import apis, hosts, pmc, s2orc

PROSE = ("The members of the panel were asked about their use of the news and of the "
         "platforms on which they read it, and the answers were compared with the logs. ")


def record(doi, title, item_type="journalArticle", arxiv=""):
    return {"itemType": item_type, "title": title, "DOI": doi, "date": "2024",
            "creators": [{"creatorType": "author", "lastName": "Doe", "firstName": "Jane"}],
            **({"archiveID": f"arXiv:{arxiv}"} if arxiv else {})}


def passage(text=PROSE):
    return Passage(text=text, embed_text=text, pages="", part="body", section="Intro")


# --- which copy an item keeps ---------------------------------------------------------


def test_an_upload_is_kept_and_a_later_version_replaces_an_earlier_one():
    assert extractions.takes(None, None)
    assert not extractions.takes({"source": "upload", "version": None}, "publishedVersion")
    held = {"source": "s2orc", "version": "submittedVersion"}
    assert extractions.takes(held, "acceptedVersion") and extractions.takes(held, "publishedVersion")
    assert not extractions.takes(held, "submittedVersion") and not extractions.takes(held, None)
    assert not extractions.takes({"source": "pmc", "version": "publishedVersion"}, "publishedVersion")


def test_store_replaces_the_passages_and_records_the_source(db):
    key, _ = collection.admit(db, record("10.1000/a", "A study of news use"), "surveillance")
    extractions.store(db, key, [passage(), passage()], source="s2orc", format="s2orc",
                      source_id="7@2026-12-08", version="submittedVersion", copy_licence="CCBY")
    extractions.store(db, key, [passage()], source="pmc", format="jats", source_id="PMC1.1",
                      version="publishedVersion")
    rows = db.execute("SELECT section, embedding FROM passages WHERE item = %s", (key,)).fetchall()
    assert [r["section"] for r in rows] == ["Intro"] and rows[0]["embedding"] is None
    held = extractions.record(db, key)
    assert (held["source"], held["version"], held["source_id"]) == ("pmc", "publishedVersion", "PMC1.1")
    assert collection.get(db, key)["has_extractions"]
    extractions.remove(db, key)
    assert extractions.record(db, key) is None and not collection.get(db, key)["has_extractions"]


# --- conduct toward hosts -----------------------------------------------------------------


def test_requests_to_one_host_are_spaced(monkeypatch):
    monkeypatch.setattr(hosts, "PACES", {"a.example": 2.0})
    waits = []
    for _ in range(3):
        hosts.before("https://a.example/x", sleep=waits.append)
    hosts.before("https://b.example/x", sleep=waits.append)  # another host waits for no one
    assert len(waits) == 2 and 1.9 < waits[0] <= 2.0 and 3.9 < waits[1] <= 4.0


def test_a_named_wait_is_obeyed_and_a_long_one_stops_the_host():
    waits = []
    assert hosts.refused("https://a.example/x", "7", sleep=waits.append) and waits == [7.0]
    assert not hosts.refused("https://a.example/x", None, sleep=waits.append)  # the caller's rule
    with pytest.raises(hosts.Stopped):
        hosts.refused("https://a.example/x", "3600", sleep=waits.append)
    with pytest.raises(hosts.Stopped, match="left alone"):
        hosts.before("https://a.example/y")
    hosts.before("https://b.example/y")


def test_stops_and_counts_outlast_the_process(db):
    hosts.before("https://a.example/x")
    hosts.refused("https://a.example/x")
    hosts.stop("https://a.example/x", "refused 4 requests in a row")
    hosts.save(db)
    usage = db.execute("SELECT host, requests, refused FROM host_usage").fetchall()
    assert [(u["host"], u["requests"], u["refused"]) for u in usage] == [("a.example", 1, 1)]
    hosts.reset()  # a new process
    hosts.before("https://a.example/x")
    hosts.reset()
    hosts.load(db)
    with pytest.raises(hosts.Stopped):
        hosts.before("https://a.example/x")


class Reply:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code, self.content, self.headers = status, body, headers or {}
        self.raw = io.BytesIO(body)

    def json(self):
        return json.loads(self.content)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Web:
    """A session answering from a table of address -> reply (or list of
    replies, given in turn)."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, **kw):
        self.asked.append(url)
        reply = self.pages.get(url, Reply(404))
        return reply.pop(0) if isinstance(reply, list) else reply

    def request(self, method, url, **kw):
        return self.get(url, **kw)


def test_a_host_that_keeps_refusing_is_left_alone(monkeypatch):
    monkeypatch.setattr(apis.time, "sleep", lambda _: None)
    web = Web({"https://a.example/x": [Reply(429), Reply(429, headers={"Retry-After": "0"})]})
    with pytest.raises(hosts.Stopped):
        apis.request_json(web, "GET", "https://a.example/x", attempts=2)
    with pytest.raises(hosts.Stopped):
        apis.request_bytes(web, "https://a.example/other")
    assert len(web.asked) == 2  # the third request was never sent


# --- the sources ----------------------------------------------------------------------------

JATS = (f"<article><body><sec><title>Introduction</title><p>{PROSE}</p><p>{PROSE}</p></sec>"
        "</body></article>").encode()


def bucket(pmcid, numbers=(1,), xml=JATS, **meta):
    listing = "".join(f"<Key>metadata/{pmcid}.{n}.json</Key>" for n in numbers).encode()
    name = f"{pmcid}.{max(numbers)}"
    return {f"{pmc.BUCKET}?list-type=2&prefix=metadata/{pmcid}.": Reply(body=listing),
            f"{pmc.BUCKET}metadata/{name}.json": Reply(body=json.dumps(
                {"license_code": "CC BY", "is_manuscript": False, "is_retracted": False, **meta}).encode()),
            f"{pmc.BUCKET}{name}/{name}.xml": Reply(body=xml)}


def ids_table(*pairs):
    lines = "DOI,PMCID,Release Date\n" + "".join(f"{doi},{pmcid},\n" for doi, pmcid in pairs)
    return {pmc.IDS: Reply(body=gzip.compress(lines.encode()))}


def test_pmc_gives_the_latest_version_with_its_licence_and_kind():
    copy = pmc.fetch(Web(bucket("PMC77", numbers=(1, 3), is_manuscript=True, license_code="TDM")), "PMC77")
    assert (copy.source_id, copy.version, copy.licence, copy.retracted) == (
        "PMC77.3", "acceptedVersion", "TDM", False)
    assert pmc.fetch(Web({}), "PMC78") is None
    assert list(pmc.ids(Web(ids_table(("10.1000/A", "PMC1"), ("10.1000/b", "PMC2"))), {"10.1000/a"})) == [
        ("10.1000/a", "PMC1")]


def s2_record(corpusid, doi="", arxiv="", url=""):
    text = f"{PROSE}\n\n{PROSE}"
    half = len(PROSE)
    return {"corpusid": corpusid,
            "openaccessinfo": {"externalids": {"DOI": doi or None, "ArXiv": arxiv or None},
                               "license": "CCBY", "url": url},
            "body": {"text": text, "annotations": {"paragraph": json.dumps(
                [{"start": 0, "end": half}, {"start": half + 2, "end": len(text)}])}}}


def test_s2orc_reads_identifiers_without_parsing_the_record():
    line = json.dumps(s2_record(5, doi="10.1000/ABC", arxiv="2301.00001v2")).encode()
    assert s2orc.identifiers(line) == ("10.1000/abc", "2301.00001")
    assert s2orc.identifiers(b"{}") == ("", "")


# --- the weekly run -------------------------------------------------------------------------


def s2_pages(start, end, records, withdrawn=()):
    update = gzip.compress("".join(json.dumps(r) + "\n" for r in records).encode())
    delete = gzip.compress("".join(json.dumps({"corpusid": c}) + "\n" for c in withdrawn).encode())
    return {f"{s2orc.DATASETS}/release/latest": Reply(body=json.dumps({"release_id": end}).encode()),
            f"{s2orc.DATASETS}/diffs/{start}/to/{end}/s2orc_v2": Reply(body=json.dumps({"diffs": [
                {"from_release": start, "to_release": end, "update_files": ["https://files.example/u1"],
                 "delete_files": ["https://files.example/d1"]}]}).encode()),
            "https://files.example/u1": Reply(body=update),
            "https://files.example/d1": Reply(body=delete)}


@pytest.fixture
def s2_key(monkeypatch):
    monkeypatch.setenv("S2_API_KEY", "test-key")
    monkeypatch.setattr(apis.time, "sleep", lambda _: None)


def test_the_run_takes_texts_from_both_sources_and_remembers_what_it_did(db, tmp_path, s2_key):
    a, _ = collection.admit(db, record("10.1000/a", "A study of news use"), "surveillance")
    b, _ = collection.admit(db, record("10.1000/b", "Platforms and their publics"), "surveillance")
    c, _ = collection.admit(db, record("10.1000/c", "A retracted finding"), "surveillance")
    d, _ = collection.admit(db, record("10.48550/arxiv.2301.00001", "A preprint on agents",
                                       "preprint", arxiv="2301.00001"), "surveillance")
    e, _ = collection.admit(db, record("10.1000/e", "Not in the bucket"), "surveillance")
    db.commit()
    acquisition.start_from(db, "2026-12-08")
    web = Web({**ids_table(("10.1000/a", "PMC1"), ("10.1000/c", "PMC3"), ("10.1000/e", "PMC5")),
               **bucket("PMC1"), **bucket("PMC3", is_retracted=True),
               **s2_pages("2026-12-08", "2026-12-15", [
                   s2_record(11, doi="10.1000/a", url="https://arxiv.org/abs/2401.1"),   # a has the published text
                   s2_record(12, doi="10.1000/b", url="https://arxiv.org/abs/2401.2"),
                   s2_record(13, arxiv="2301.00001", url="https://arxiv.org/abs/2301.00001"),
                   s2_record(14, doi="10.9000/unknown", url="https://doi.org/10.9000/unknown")])})
    counts = acquisition.run(db, session=web, data=tmp_path, report=lambda _: None)
    held = {r["item"]: (r["source"], r["version"], r["copy_licence"])
            for r in db.execute("SELECT * FROM extractions").fetchall()}
    assert held == {a: ("pmc", "publishedVersion", "CC BY"), b: ("s2orc", "submittedVersion", "CCBY"),
                    d: ("s2orc", "submittedVersion", "CCBY")}
    assert counts["pmc texts"] == 1 and counts["s2orc texts"] == 2 and counts["passages"] == 6
    assert counts["pmc retracted"] == 1 and counts["pmc not in the bucket"] == 1
    assert acquisition.last_release(db) == "2026-12-15"
    assert (tmp_path / "sources" / "pmc" / ".1" / "PMC1.1.xml.gz").exists() or list(
        (tmp_path / "sources" / "pmc").rglob("PMC1.1.xml.gz"))
    assert "3 texts (1 PMC, 2 Semantic Scholar)" in acquisition.summary(counts)
    misses = {r["item"]: r["reason"] for r in db.execute("SELECT * FROM acquisition_misses")}
    assert misses == {c: "retracted", e: "not in the bucket"}

    # a week later: the published text of b arrives and replaces the preprint text; the
    # record of d is withdrawn; the misses are not asked again
    later = Web({**ids_table(("10.1000/b", "PMC2"), ("10.1000/c", "PMC3"), ("10.1000/e", "PMC5")),
                 **bucket("PMC2"),
                 **s2_pages("2026-12-15", "2026-12-22", [], withdrawn=[13])})
    counts = acquisition.run(db, session=later, data=tmp_path, report=lambda _: None)
    assert extractions.record(db, b)["version"] == "publishedVersion"
    assert extractions.record(db, d) is None and counts["s2orc withdrawn"] == 1
    assert not any("PMC3" in url or "PMC5" in url for url in later.asked)


def test_the_semantic_scholar_step_waits_for_a_key_and_a_starting_release(db, monkeypatch):
    monkeypatch.delenv("S2_API_KEY", raising=False)
    apis.configure("", "")
    counts = acquisition.run(db, sources=("s2orc",), session=Web({}), report=lambda _: None)
    assert counts["s2orc"].startswith("skipped: no starting release")
    acquisition.start_from(db, "2026-12-08")
    counts = acquisition.run(db, sources=("s2orc",), session=Web({}), report=lambda _: None)
    assert counts["s2orc"].startswith("skipped: no Semantic Scholar key")
    with pytest.raises(ValueError):
        acquisition.start_from(db, "latest")


def test_a_source_that_refuses_ends_its_step_only(db, s2_key, monkeypatch):
    a, _ = collection.admit(db, record("10.1000/a", "A study of news use"), "surveillance")
    db.commit()
    acquisition.start_from(db, "2026-12-08")
    web = Web({**ids_table(("10.1000/a", "PMC1")), **bucket("PMC1"),
               f"{s2orc.DATASETS}/release/latest": Reply(429)})
    counts = acquisition.run(db, session=web, report=lambda _: None)
    assert counts["pmc texts"] == 1 and counts["s2orc"].startswith("stopped")
    stopped = db.execute("SELECT host FROM host_stops").fetchall()
    assert [r["host"] for r in stopped] == ["api.semanticscholar.org"]


# --- loading prepared texts -------------------------------------------------------------------


def test_prepared_texts_are_loaded_with_their_vectors(db, tmp_path):
    numpy = pytest.importorskip("numpy")
    a, _ = collection.admit(db, record("10.1000/a", "A study of news use"), "surveillance")
    b, _ = collection.admit(db, record("10.1000/b", "Platforms and their publics"), "surveillance")
    extractions.store(db, b, [passage()], source="upload", format="tei")
    db.commit()
    for folder in ("texts", "passages", "vectors"):
        (tmp_path / folder).mkdir()
    (tmp_path / "texts" / "part-003.csv").write_text(
        "item,group,item_licence,source,source_id,kind,version,copy_licence,url,passages,not_embedded,part\n"
        "10.1000/a,journal,cc-by,pmc,PMC1.1,pmc_xml,publishedVersion,CC BY,,3,1,part-003\n"
        "10.1000/b,journal,,s2orc,9@2026-12-08,s2_arxiv,submittedVersion,,,1,0,part-003\n"
        "10.1000/zzz,journal,,s2orc,8@2026-12-08,s2_doi,publishedVersion,,,1,0,part-003\n")
    rows = [{"id": 30_000_000 + n, "item": item, "n": i, "part": "body", "section": "Method",
             "artefact": False, "text": f"passage {n}"}
            for n, (item, i) in enumerate([("10.1000/a", 0), ("10.1000/a", 1), ("10.1000/a", 2),
                                           ("10.1000/b", 0), ("10.1000/zzz", 0)])]
    with gzip.open(tmp_path / "passages" / "part-003.jsonl.gz", "wt") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    vectors = numpy.zeros((4, 256), dtype=numpy.float16)
    vectors[:, 0] = [0.5, 0.25, 1.0, 0.125]
    numpy.save(tmp_path / "vectors" / "part-003.npy", vectors)
    numpy.save(tmp_path / "vectors" / "part-003.ids.npy",   # out of order; no vector for passage 1
               numpy.array([30_000_002, 30_000_000, 30_000_003, 30_000_004], dtype=numpy.int64))
    counts = acquisition.load_prepared(db, tmp_path, report=lambda _: None)
    assert counts == {"texts": 1, "passages": 3, "no such item": 1, "held already": 1,
                      "skipped": 0, "parts": 1}
    got = db.execute("SELECT idx, section, artefact, (embedding::text)::text AS v FROM passages"
                     " WHERE item = %s ORDER BY idx", (a,)).fetchall()
    assert [(r["idx"], r["artefact"]) for r in got] == [(0, False), (1, True), (2, False)]
    assert got[0]["v"].startswith("[0.25,0") and got[1]["v"] is None and got[2]["v"].startswith("[0.5,0")
    assert extractions.record(db, a)["format"] == "jats" and extractions.record(db, b)["source"] == "upload"
    assert acquisition.load_prepared(db, tmp_path, skip=frozenset({"10.1000/a"}),
                                     report=lambda _: None)["skipped"] == 1
