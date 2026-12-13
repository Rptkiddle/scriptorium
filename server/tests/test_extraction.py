"""From a PDF to passages with a fake GROBID: the TEI is kept and reused, a
PDF GROBID rejects or one without body text is a failure with its reason,
and an unavailable GROBID is reported as such."""

import pytest

import logins

from scriptorium_server.extraction import ParseError, parse_pdf
from scriptorium_server.grobid import GrobidUnavailable
from scriptorium_server.tei import TeiStore

PROSE = ("the model of the network is a way to see how the group and its members"
         " act in the world")
TABLE = " ".join(f"{i}.{i} 0.{i}" for i in range(30))


def tei(*paragraphs: str) -> bytes:
    body = "".join(f'<p><s coords="{n},1,1,1,1">{t}</s></p>' for n, t in enumerate(paragraphs, 1))
    return ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text>'
            f"<body><div>{body}</div></body><back/></text></TEI>").encode()


class FakeGrobid:
    def __init__(self, reply=None, start_error=None):
        self.reply = reply or (200, tei(PROSE + " one", TABLE, PROSE + " two"))
        self.start_error = start_error
        self.calls: list[str] = []

    def version(self):
        return "test"

    def parse(self, pdf):
        if self.start_error:
            raise GrobidUnavailable(self.start_error)
        self.calls.append(str(pdf))
        return self.reply


@pytest.fixture
def store(tmp_path):
    return TeiStore(tmp_path / "tei")


def test_grobid_reads_a_new_pdf_and_artefacts_are_marked(store):
    grobid = FakeGrobid()
    found = parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, grobid)
    assert grobid.calls == ["/pdfs/k1.pdf"]
    assert [p.artefact for p in found] == [False, True, False]
    assert found[0].text == PROSE + " one"


def test_a_stored_tei_of_the_same_pdf_is_used_without_grobid(store):
    parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, FakeGrobid())
    again = FakeGrobid()
    assert len(parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, again)) == 3
    assert again.calls == []
    parse_pdf("K1", "/pdfs/k1.pdf", "hash-2", store, again)  # another file: read again
    assert again.calls == ["/pdfs/k1.pdf"]


def test_a_pdf_grobid_rejects_fails_with_grobids_reason(store):
    with pytest.raises(ParseError) as failure:
        parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, FakeGrobid((500, b"[NO_BLOCKS] nothing")))
    assert failure.value.item_key == "K1" and "[NO_BLOCKS]" in failure.value.reason
    assert not store.usable("K1", "hash-1")


def test_no_body_text_is_a_failure(store):
    with pytest.raises(ParseError) as failure:
        parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, FakeGrobid((200, tei())))
    assert "a scan" in failure.value.reason


def test_an_unavailable_grobid_is_not_a_parse_failure(store):
    with pytest.raises(GrobidUnavailable):
        parse_pdf("K1", "/pdfs/k1.pdf", "hash-1", store, FakeGrobid(start_error="no Java"))
    assert store.latest() == {}


# --- is this PDF the publication? ------------------------------------------------

from scriptorium_server.extraction import mismatch  # noqa: E402

BODY = " ".join([PROSE + " one", PROSE + " two"])


def tei_of(title="", surnames=(), doi="", body=BODY, cited="") -> bytes:
    authors = "".join(f"<author><persName><surname>{s}</surname></persName></author>"
                      for s in surnames)
    idno = f'<idno type="DOI">{doi}</idno>' if doi else ""
    refs = (f'<div type="references"><listBibl><biblStruct><analytic><title>{cited}</title>'
            '</analytic></biblStruct></listBibl></div>') if cited else ""
    return ('<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>'
            f'<title level="a" type="main">{title}</title></titleStmt><sourceDesc><biblStruct>'
            f'<analytic>{authors}<title>{title}</title></analytic>{idno}</biblStruct></sourceDesc>'
            '</fileDesc></teiHeader><text><body><div>'
            f'<p><s coords="1,1,1,1,1">{body}</s></p></div></body><back>{refs}</back></text></TEI>').encode()


TITLE = "Echo chambers in online news: a review"
CREATORS = [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}]


@pytest.mark.parametrize("tei_xml", [
    tei_of(TITLE),
    tei_of("Echo Chambers in Online News"),                     # subtitle missing
    tei_of("nature human behaviour", doi="10.1000/ABC"),        # journal name read; DOI agrees
    tei_of("", body=f"{TITLE} {BODY}"),                         # title at the start of the text
])
def test_the_right_publication_is_accepted(tei_xml):
    assert mismatch(tei_xml, TITLE, CREATORS, "10.1000/abc") is None


@pytest.mark.parametrize("tei_xml", [
    tei_of("A model of opinion dynamics", ["Lovelace"]),        # same author, other paper
    tei_of("Echo chambers in news online", ["Lovelace"]),       # same author, near title
    tei_of("nature human behaviour", doi="10.1000/other"),
    tei_of("A model of opinion dynamics", cited=TITLE),         # cites the item
    tei_of("A model of opinion dynamics",                       # cites it in a footnote far on
           body=" ".join([PROSE] * 20) + f" as shown in {TITLE}"),
    tei_of(""),
])
def test_another_publication_is_refused_with_a_reason(tei_xml):
    assert "title" in mismatch(tei_xml, TITLE, CREATORS, "10.1000/abc")


def test_a_short_title_on_the_front_is_not_enough():
    short = "Garbage in, garbage out?"
    assert mismatch(tei_of("Data quality in annotation", body=f"{short} {BODY}"), short, CREATORS)


# --- the extraction job ---------------------------------------------------------------

import pikepdf  # noqa: E402

from scriptorium_server import items as collection  # noqa: E402
from scriptorium_server import jobs, members  # noqa: E402
from scriptorium_server.embedding import FakeEmbedder  # noqa: E402
from scriptorium_server.reproduction_store import ReproductionStore, digest  # noqa: E402
from scriptorium_server.extraction import Context, Rejected, process  # noqa: E402

RECORD = {"itemType": "journalArticle", "title": TITLE, "creators": CREATORS,
          "DOI": "10.1000/abc", "date": "2025"}


class FakeTeiGrobid(FakeGrobid):
    def __init__(self, tei_xml=None, **kwargs):
        super().__init__(reply=(200, tei_xml or tei_of(TITLE, ["Lovelace"], "10.1000/abc")),
                         **kwargs)


@pytest.fixture
def pdf_upload(tmp_path):
    def make(name="uploaded.pdf"):
        pdf = pikepdf.new()
        pdf.add_blank_page(page_size=(100, 100))
        pdf.docinfo["/Author"] = "Jane Doe"
        path = tmp_path / "holding" / name
        path.parent.mkdir(exist_ok=True)
        pdf.save(path)
        return path
    return make


@pytest.fixture
def ctx(tmp_path):
    def make(grobid=None, registry=None, licence=None):
        return Context(grobid=grobid or FakeTeiGrobid(), tei=TeiStore(tmp_path / "tei"),
                       reproductions=ReproductionStore(tmp_path / "data"), embedder=FakeEmbedder(),
                       registry=registry, licence=licence)
    return make


def job(payload, member=None):
    return jobs.Job(1, "extraction", payload, member, None)


def test_a_donated_pdf_becomes_passages_and_one_stripped_file(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    db.commit()
    pdf = pdf_upload()
    context = ctx()
    summary = process(db, job({"file": str(pdf), "item": key}), context)
    assert "paragraphs from the uploaded PDF" in summary
    rows = db.execute("SELECT idx, part, embedding IS NOT NULL AS has_vector, artefact"
                      " FROM passages WHERE item = %s ORDER BY idx", (key,)).fetchall()
    assert rows and all(r["has_vector"] or r["artefact"] for r in rows)
    (stored,) = db.execute("SELECT sha256, source_md5 FROM reproductions WHERE item = %s", (key,)).fetchall()
    assert b"Jane Doe" not in context.reproductions.path(stored["sha256"]).read_bytes()
    assert db.execute("SELECT has_extractions FROM items WHERE key = %s", (key,)).fetchone()["has_extractions"]
    assert not pdf.exists() and context.tei.usable(key, stored["source_md5"])
    assert process(db, job({"file": str(pdf), "item": key}), context).startswith("nothing to do")


def test_wrong_document_fails_and_is_not_kept(db, ctx, pdf_upload, tmp_path):
    key, _ = collection.admit(db, RECORD, "surveillance")
    member = logins.member(db, "ada")
    pdf = pdf_upload()
    wrong = FakeTeiGrobid(tei_of("A model of opinion dynamics", ["Smith"]))
    jobs.enqueue(db, "extraction", {"file": str(pdf), "item": key}, member)
    db.commit()
    handlers = {"extraction": lambda conn, j: process(conn, j, ctx(grobid=wrong))}
    jobs.run_worker(db, tmp_path / "runs", handlers, until_idle=True)
    row = db.execute("SELECT status, error, member FROM jobs").fetchone()
    assert row["status"] == "failed" and "not kept" in row["error"] and "title" in row["error"]
    assert row["member"] == member  # the member's progress shows it
    assert not pdf.exists()
    assert db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 0
    assert db.execute("SELECT count(*) AS n FROM passages").fetchone()["n"] == 0
    assert not (tmp_path / "data" / "pdfs").exists() or not any((tmp_path / "data" / "pdfs").rglob("*.pdf"))


def test_donation_outside_collection_creates_item(db, ctx, pdf_upload):
    logins.member(db, "ada")
    member = db.execute("SELECT id FROM members").fetchone()["id"]
    db.commit()
    asked = []

    def registry(kind, value):
        asked.append((kind, value))
        return dict(RECORD), None

    process(db, job({"file": str(pdf_upload()), "identifier": "https://doi.org/10.1000/ABC"}, member),
            ctx(registry=registry))
    assert asked == [("doi", "10.1000/abc")]
    item = db.execute("SELECT key, provenance_kind, provenance_member, has_extractions,"
                      " embedding IS NOT NULL AS has_vector FROM items").fetchone()
    assert (item["provenance_kind"], item["provenance_member"], item["has_extractions"]) == (
        "user_activity", member, True)
    assert item["has_vector"]  # item search can find it


def test_the_doi_on_the_first_page_names_the_publication_when_none_is_given(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    db.commit()
    process(db, job({"file": str(pdf_upload())}), ctx())
    assert db.execute("SELECT item FROM reproductions").fetchone()["item"] == key


def test_an_unknown_identifier_is_refused_and_the_file_let_go(db, ctx, pdf_upload):
    pdf = pdf_upload()
    with pytest.raises(Rejected, match="does not know"):
        process(db, job({"file": str(pdf), "identifier": "10.1000/nothing"}),
                ctx(registry=lambda kind, value: None))
    assert not pdf.exists()


def test_grobid_unavailable_keeps_the_file_for_another_try(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    db.commit()
    pdf = pdf_upload()
    with pytest.raises(GrobidUnavailable):
        process(db, job({"file": str(pdf), "item": key}), ctx(grobid=FakeTeiGrobid(start_error="down")))
    assert pdf.exists()


def test_the_awaited_seed_pdf_is_stored_without_parsing(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    pdf = pdf_upload()
    db.execute("INSERT INTO reproduction_fingerprints (md5, item) VALUES (%s, %s)", (digest(pdf, "md5"), key))
    db.commit()
    grobid = FakeTeiGrobid()
    process(db, job({"file": str(pdf), "item": key}), ctx(grobid=grobid))
    assert grobid.calls == []
    assert db.execute("SELECT count(*) AS n FROM reproduction_fingerprints").fetchone()["n"] == 0
    assert db.execute("SELECT item FROM reproductions").fetchone()["item"] == key


def test_an_item_with_a_pdf_keeps_it(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    db.execute("INSERT INTO reproductions (sha256, item, bytes) VALUES ('s0', %s, 1)", (key,))
    db.commit()
    pdf = pdf_upload()
    assert "has a PDF already" in process(db, job({"file": str(pdf), "item": key}), ctx())
    assert not pdf.exists()



def test_an_arxiv_id_on_the_first_page_names_the_publication_when_none_is_given(db, ctx, pdf_upload):
    record = {**RECORD, "itemType": "preprint", "DOI": "", "archiveID": "arXiv:2501.01234"}
    key, _ = collection.admit(db, record, "surveillance")
    db.commit()
    arxiv_tei = tei_of(TITLE).replace(b"</biblStruct>", b'<idno type="arXiv">arXiv:2501.01234v2</idno></biblStruct>')
    process(db, job({"file": str(pdf_upload())}), ctx(grobid=FakeTeiGrobid(arxiv_tei)))
    assert db.execute("SELECT item FROM reproductions").fetchone()["item"] == key


def test_an_arxiv_stamp_with_version_and_category_names_the_publication(db, ctx, pdf_upload):
    record = {**RECORD, "itemType": "preprint", "DOI": "", "archiveID": "arXiv:2501.01234"}
    key, _ = collection.admit(db, record, "surveillance")
    db.commit()
    stamp = b'<idno type="arXiv">arXiv:2501.01234v2[cs.SI]</idno></biblStruct>'
    process(db, job({"file": str(pdf_upload())}),
            ctx(grobid=FakeTeiGrobid(tei_of(TITLE).replace(b"</biblStruct>", stamp))))
    assert db.execute("SELECT item FROM reproductions").fetchone()["item"] == key


def test_a_misread_doi_on_the_first_page_gives_way_to_the_title(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    db.commit()
    misread = tei_of(TITLE, ["Lovelace"], "10.1000/ab")  # cut short: the registry has no such DOI
    process(db, job({"file": str(pdf_upload())}),
            ctx(grobid=FakeTeiGrobid(misread), registry=lambda kind, value: None))
    assert db.execute("SELECT item FROM reproductions").fetchone()["item"] == key


def test_a_misread_doi_and_a_title_no_item_has_is_refused(db, ctx, pdf_upload):
    pdf = pdf_upload()
    misread = tei_of("A title that no item in the collection has", ["Lovelace"], "10.1000/ab")
    with pytest.raises(Rejected, match="does not know 10.1000/ab"):
        process(db, job({"file": str(pdf)}),
                ctx(grobid=FakeTeiGrobid(misread), registry=lambda kind, value: None))
    assert not pdf.exists()


# --- who may read the extractions an upload brings (access.py) -------------------

from scriptorium_server import access  # noqa: E402


def test_the_member_whose_pdf_is_stored_may_read_its_extractions(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    process(db, job({"file": str(pdf_upload()), "item": key}, ada), ctx())
    assert access.possesses(db, key, ada) and not access.possesses(db, key, grace)
    assert not access.is_open(db, key)


def test_the_stored_file_sent_again_earns_access_without_a_parse(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    first = pdf_upload()
    data = first.read_bytes()
    process(db, job({"file": str(first), "item": key}, ada), ctx())
    again = pdf_upload("again.pdf")
    again.write_bytes(data)
    grobid = FakeTeiGrobid()
    summary = process(db, job({"file": str(again), "item": key}, grace), ctx(grobid=grobid))
    assert "can now read its extractions" in summary and grobid.calls == []
    assert access.possesses(db, key, grace) and not again.exists()
    assert db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 1


def test_another_copy_earns_access_only_when_it_is_the_publication(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    process(db, job({"file": str(pdf_upload()), "item": key}, ada), ctx())

    def other(name):
        path = pdf_upload(name)
        path.write_bytes(path.read_bytes() + b"\n% another copy\n")
        return path

    wrong = FakeTeiGrobid(tei_of("A model of opinion dynamics", ["Smith"]))
    with pytest.raises(Rejected):
        process(db, job({"file": str(other("wrong.pdf")), "item": key}, grace), ctx(grobid=wrong))
    assert not access.possesses(db, key, grace)
    right = FakeTeiGrobid()
    summary = process(db, job({"file": str(other("right.pdf")), "item": key}, grace),
                      ctx(grobid=right))
    assert "can now read its extractions" in summary and len(right.calls) == 1
    assert access.possesses(db, key, grace)
    assert db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 1


def test_an_upload_for_an_open_full_text_is_let_go_unchecked(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    process(db, job({"file": str(pdf_upload()), "item": key}, ada), ctx())
    access.record_licence(db, key, "cc-by")
    db.commit()
    grobid = FakeTeiGrobid()
    summary = process(db, job({"file": str(pdf_upload("b.pdf")), "item": key}, grace),
                      ctx(grobid=grobid))
    assert summary.endswith("this one was let go") and grobid.calls == []
    assert not access.possesses(db, key, grace)  # nothing to earn: it is open


def test_the_licence_is_read_when_a_pdf_arrives(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    asked = []

    def read(conn, item):
        asked.append(item)
        access.record_licence(conn, item, "cc-by")

    process(db, job({"file": str(pdf_upload()), "item": key}), ctx(licence=read))
    assert asked == [key] and access.is_open(db, key)


def storing(context, value):
    context.storage = value
    return context


def test_with_storage_off_the_full_text_is_made_and_the_pdf_is_not_kept(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada = logins.member(db, "ada")
    pdf = pdf_upload()
    context = storing(ctx(), "off")
    summary = process(db, job({"file": str(pdf), "item": key}, ada), context)
    assert summary.endswith("the PDF itself is not kept") and not pdf.exists()
    assert db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 0
    assert not list((context.reproductions.dir).rglob("*.pdf"))
    assert db.execute("SELECT count(*) AS n FROM passages WHERE item = %s", (key,)).fetchone()["n"]
    assert db.execute("SELECT has_extractions FROM items WHERE key = %s", (key,)).fetchone()["has_extractions"]
    assert access.possesses(db, key, ada) and context.tei.path(key).exists()


def test_with_storage_off_the_same_file_sent_again_earns_access_without_a_parse(db, ctx, pdf_upload):
    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    first = pdf_upload()
    data = first.read_bytes()
    process(db, job({"file": str(first), "item": key}, ada), storing(ctx(), "off"))
    again = pdf_upload("again.pdf")
    again.write_bytes(data)
    grobid = FakeTeiGrobid()
    summary = process(db, job({"file": str(again), "item": key}, grace),
                      storing(ctx(grobid=grobid), "off"))
    assert summary.startswith("already held") and "can now read its extractions" in summary
    assert grobid.calls == [] and access.possesses(db, key, grace) and not again.exists()
    passages_before = db.execute("SELECT count(*) AS n FROM passages").fetchone()["n"]
    wrong = FakeTeiGrobid(tei_of("A model of opinion dynamics", ["Smith"]))
    other = pdf_upload("other.pdf")
    other.write_bytes(data + b"\n% another copy\n")
    carol = logins.member(db, "carol")
    with pytest.raises(Rejected):
        process(db, job({"file": str(other), "item": key}, carol), storing(ctx(grobid=wrong), "off"))
    assert not access.possesses(db, key, carol)
    assert db.execute("SELECT count(*) AS n FROM passages").fetchone()["n"] == passages_before


def test_storage_open_keeps_only_the_pdf_of_an_open_publication(db, ctx, pdf_upload):
    closed, _ = collection.admit(db, RECORD, "surveillance")
    opened, _ = collection.admit(db, {**RECORD, "DOI": "10.1000/open", "title": TITLE + " again"},
                                 "surveillance")
    access.record_licence(db, opened, "cc-by")
    db.commit()
    process(db, job({"file": str(pdf_upload("a.pdf")), "item": closed}), storing(ctx(), "open"))
    grobid = FakeTeiGrobid(tei_of(TITLE + " again", ["Lovelace"], "10.1000/open"))
    process(db, job({"file": str(pdf_upload("b.pdf")), "item": opened}),
            storing(ctx(grobid=grobid), "open"))
    assert [r["item"] for r in db.execute("SELECT item FROM reproductions")] == [opened]
    assert db.execute("SELECT count(*) AS n FROM items WHERE has_extractions").fetchone()["n"] == 2


def test_discard_deletes_the_held_pdfs_the_setting_does_not_keep(db, ctx, pdf_upload):
    from scriptorium_server import reproductions

    key, _ = collection.admit(db, RECORD, "surveillance")
    ada, grace = logins.member(db, "ada"), logins.member(db, "grace")
    first = pdf_upload()
    data = first.read_bytes()
    context = ctx()
    process(db, job({"file": str(first), "item": key}, ada), context)
    (stored,) = db.execute("SELECT sha256 FROM reproductions").fetchall()
    path = context.reproductions.path(stored["sha256"])
    assert reproductions.discard(db, context.reproductions, "all", apply=True)["deleted"] == 0
    report = reproductions.discard(db, context.reproductions, "off")
    assert report["discard"] == 1 and report["deleted"] == 0 and path.exists()
    done = reproductions.discard(db, context.reproductions, "off", apply=True)
    assert done["deleted"] == 1 and not path.exists()
    assert db.execute("SELECT count(*) AS n FROM reproductions").fetchone()["n"] == 0
    assert db.execute("SELECT count(*) AS n FROM passages WHERE item = %s", (key,)).fetchone()["n"]
    assert access.possesses(db, key, ada)
    assert reproductions.discard(db, context.reproductions, "off", apply=True)["held"] == 0
    again = pdf_upload("again.pdf")  # the discarded file is still recognised by its MD5
    again.write_bytes(data)
    grobid = FakeTeiGrobid()
    summary = process(db, job({"file": str(again), "item": key}, grace),
                      storing(ctx(grobid=grobid), "off"))
    assert "can now read its extractions" in summary and grobid.calls == []


def test_a_pdf_of_a_book_chapter_is_refused_and_no_item_is_made(db, ctx, pdf_upload):
    def registry(kind, value):
        raise collection.NotAdmitted("Scriptorium does not admit this kind of publication"
                                     " (Crossref type book-chapter)")

    pdf = pdf_upload()
    with pytest.raises(Rejected, match="Crossref type book-chapter"):
        process(db, job({"file": str(pdf), "identifier": "10.1000/chapter"}),
                ctx(registry=registry))
    assert not pdf.exists()
    assert db.execute("SELECT count(*) AS n FROM items").fetchone()["n"] == 0


def test_a_pdf_over_the_page_limit_is_not_read_and_its_publication_is_still_added(db, ctx, pdf_upload):
    def registry(kind, value):
        return {**RECORD, "DOI": value}, None

    grobid = FakeTeiGrobid()
    context = ctx(grobid=grobid, registry=registry)
    context.max_pages = 2
    long = pdf_upload("long.pdf")
    with pikepdf.open(long, allow_overwriting_input=True) as pdf:
        for _ in range(2):
            pdf.add_blank_page(page_size=(100, 100))
        pdf.save(long)
    with pytest.raises(Rejected, match="has 3 pages; this server reads PDFs of at most 2"):
        process(db, job({"file": str(long), "identifier": "10.1000/abc"}), context)
    assert grobid.calls == [] and not long.exists()
    (item,) = db.execute("SELECT has_extractions FROM items").fetchall()
    assert not item["has_extractions"]
    assert db.execute("SELECT count(*) AS n FROM passages").fetchone()["n"] == 0
    with pytest.raises(Rejected, match="at most 2"):  # no identifier: counted before GROBID
        other = pdf_upload("other.pdf")
        with pikepdf.open(other, allow_overwriting_input=True) as pdf:
            for _ in range(2):
                pdf.add_blank_page(page_size=(100, 100))
            pdf.save(other)
        process(db, job({"file": str(other)}), context)
    assert grobid.calls == []
    short = pdf_upload("short.pdf")
    assert "paragraphs" in process(db, job({"file": str(short), "identifier": "10.1000/abc"}), context)
