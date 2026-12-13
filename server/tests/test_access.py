"""Who may read extractions: the licence kept with each item as it comes in,
read from the fetched files or from OpenAlex for items held before, and the
rule itself for a caller that names no member."""

import gzip
import json

from scriptorium_server import access, intake, items, licences, load, retrieval
from scriptorium_server.embedding import FakeEmbedder, embed_pending_passages
from scriptorium_server.sources import openalex

from test_intake import NO_DOI, WORK, serve, venue  # noqa: F401


def licensed(work, licence):
    return {**work, "primary_location": {**work["primary_location"], "license": licence}}


def licence_of(db, doi=None, key=None):
    row = db.execute("SELECT l.licence, l.item FROM item_licences l JOIN items i ON i.key = l.item"
                     " WHERE lower(i.doi) = %s OR i.key = %s", (doi, key)).fetchone()
    return row["licence"] if row else access.NOT_READ


def save(folder, source_id, works):
    folder.mkdir(exist_ok=True)
    with gzip.open(folder / f"{source_id}.jsonl.gz", "wt", encoding="utf-8") as f:
        for w in works:
            f.write(json.dumps(w) + "\n")
    return folder / f"{source_id}.jsonl.gz"


# --- the licence as the source gives it ------------------------------------------


def test_the_licence_is_that_of_the_primary_location():
    assert openalex.licence(licensed(WORK, "cc-by")) == "cc-by"
    assert openalex.licence(licensed(WORK, "https://openalex.org/licenses/CC-BY-NC-ND")) == "cc-by-nc-nd"
    assert openalex.licence(WORK) is None and openalex.licence({"primary_location": None}) is None
    elsewhere = {**WORK, "best_oa_location": {"license": "cc-by"},
                 "locations": [{"license": None}, {"license": "cc-by"}]}
    assert openalex.licence(elsewhere) is None  # another copy's licence is not the work's


def test_only_named_open_licences_open_a_extractions(db):
    key = items.insert(db, {"itemType": "journalArticle", "title": "A paper"}, "surveillance")
    assert not access.is_open(db, key)  # not read: closed
    for name in ("cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd",
                 "public-domain"):
        access.record_licence(db, key, name)
        assert access.is_open(db, key), name
    for name in ("other-oa", None, "publisher-specific-oa"):
        access.record_licence(db, key, name)
        assert not access.is_open(db, key), name


# --- kept as a work is admitted ---------------------------------------------------


def test_the_surveillance_keeps_each_works_licence(db, venue, tmp_path, monkeypatch):
    serve(monkeypatch, [licensed(WORK, "cc-by"), NO_DOI])
    intake.backfill(db, venue, tmp_path)
    assert licence_of(db, "10.1234/a") == "cc-by"
    rows = db.execute("SELECT licence FROM item_licences").fetchall()
    assert sorted(str(r["licence"]) for r in rows) == ["None", "cc-by"]  # none recorded is kept too


def test_a_held_paper_takes_the_licence_of_its_work(db, venue):
    key = items.insert(db, {"itemType": "journalArticle", "title": "Something else",
                            "DOI": "10.1234/a"}, "user_activity")
    assert licence_of(db, key=key) == access.NOT_READ
    assert intake.admit_work(db, licensed(WORK, "cc-by-nc"), venue) == "held"
    assert licence_of(db, key=key) == "cc-by-nc"


def test_a_preprints_licence_is_not_kept_with_its_published_paper(db, venue):
    author = [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}]
    paper = items.insert(db, {"itemType": "journalArticle", "title": "Algorithmic news curation",
                              "DOI": "10.9999/published", "creators": author}, "surveillance")
    server = {**venue, "category": "Preprints", "name": "SocArXiv"}
    preprint = licensed({**WORK, "type": "preprint", "doi": "https://doi.org/10.31235/osf.io/abcde"},
                        "cc-by")
    assert intake.admit_work(db, preprint, server) == "preprint of a held paper"
    assert licence_of(db, key=paper) == access.NOT_READ
    again = {**preprint, "id": "https://openalex.org/W77"}  # now held under its recorded identifier
    assert intake.admit_work(db, again, server) == "held"
    assert licence_of(db, key=paper) == access.NOT_READ


def test_the_bulk_load_keeps_licences(db, venue, tmp_path):
    works = [licensed({**WORK, "id": f"https://openalex.org/W{n}", "title": f"Paper number {n}",
                       "doi": f"https://doi.org/10.1234/n{n}"}, tag)
             for n, tag in enumerate(["cc-by", None, "other-oa"])]
    held = items.insert(db, {"itemType": "journalArticle", "title": "Held already",
                             "DOI": "10.1234/n0"}, "user_activity")
    load.Loader(db, batch=2).load_venue(venue, save(tmp_path, "S1", works))
    assert licence_of(db, key=held) == "cc-by"  # the one-by-one path
    assert licence_of(db, "10.1234/n1") is None and licence_of(db, "10.1234/n2") == "other-oa"
    assert db.execute("SELECT count(*) AS n FROM item_licences").fetchone()["n"] == 3


# --- read afterwards, for items held before ---------------------------------------


def test_licences_are_read_from_the_fetched_files(db, venue, tmp_path):
    for n in (1, 2):
        intake.admit_work(db, {**WORK, "id": f"https://openalex.org/W{n}", "title": f"Paper {n}",
                               "doi": f"https://doi.org/10.1234/n{n}"}, venue)
    db.execute("DELETE FROM item_licences")  # as held before licences were kept
    published = items.insert(db, {"itemType": "journalArticle", "title": "A published paper",
                                  "DOI": "10.9999/published"}, "user_activity")
    db.execute("UPDATE items SET openalex_id = 'W9' WHERE key = %s", (published,))  # its preprint's ID
    db.commit()
    files = [licensed({**WORK, "id": "https://openalex.org/W1", "doi": "https://doi.org/10.1234/n1"},
                      "cc-by"),
             {**WORK, "id": "https://openalex.org/W2", "doi": "https://doi.org/10.1234/n2"},
             licensed({**WORK, "id": "https://openalex.org/W9", "type": "preprint",
                       "doi": "https://doi.org/10.31235/osf.io/abcde"}, "cc-by"),
             licensed({**WORK, "id": "https://openalex.org/W404"}, "cc-by")]
    save(tmp_path / "fetched", "S1", files)
    result = licences.from_files(db, [tmp_path / "fetched"], report=lambda line: None)
    assert result == {"files": 1, "works": 4, "matched": 2, "written": 2, "another version": 1}
    assert licence_of(db, "10.1234/n1") == "cc-by" and licence_of(db, "10.1234/n2") is None
    assert licence_of(db, key=published) == access.NOT_READ
    again = licences.from_files(db, [tmp_path / "fetched"], report=lambda line: None)
    assert again["written"] == 0  # only what is still unread


def test_a_preprint_servers_versioned_doi_names_the_same_preprint(db, tmp_path):
    key = items.insert(db, {"itemType": "preprint", "title": "An OSF preprint",
                            "repository": "PsyArXiv", "DOI": "10.31234/osf.io/u7wxf"}, "surveillance")
    db.execute("UPDATE items SET openalex_id = 'W5' WHERE key = %s", (key,))
    db.commit()
    work = licensed({**WORK, "id": "https://openalex.org/W5", "type": "preprint",
                     "doi": "https://doi.org/10.31234/osf.io/u7wxf_v1"}, "cc-by")
    save(tmp_path / "fetched", "S1", [work])
    result = licences.from_files(db, [tmp_path / "fetched"], report=lambda line: None)
    assert result["written"] == 1 and result["another version"] == 0
    assert licence_of(db, key=key) == "cc-by"


def test_licences_are_asked_of_openalex_by_id_then_doi(db, monkeypatch):
    by_id = items.insert(db, {"itemType": "journalArticle", "title": "By its OpenAlex ID"}, "surveillance")
    by_doi = items.insert(db, {"itemType": "journalArticle", "title": "By its DOI",
                               "DOI": "10.1234/doi"}, "user_activity")
    arxiv = items.insert(db, {"itemType": "preprint", "title": "An arXiv preprint",
                              "archiveID": "arXiv:2401.00001"}, "user_activity")
    unknown = items.insert(db, {"itemType": "journalArticle", "title": "Unknown to OpenAlex",
                                "DOI": "10.1234/unknown"}, "user_activity")
    nameless = items.insert(db, {"itemType": "journalArticle", "title": "An article without identifiers"},
                            "user_activity")
    other = items.insert(db, {"itemType": "journalArticle", "title": "Carries its preprint's ID",
                              "DOI": "10.1234/own"}, "user_activity")
    db.execute("UPDATE items SET openalex_id = 'W1' WHERE key = %s", (by_id,))
    db.execute("UPDATE items SET openalex_id = 'W2' WHERE key = %s", (other,))
    db.commit()
    asked = []

    def ask(session, api_key, name, values):
        asked.append((name, sorted(values)))
        known = {"W1": {"id": "https://openalex.org/W1", "type": "article",
                        "primary_location": {"license": "cc-by"}},
                 "W2": {"id": "https://openalex.org/W2", "type": "preprint",
                        "doi": "https://doi.org/10.31235/osf.io/abcde",
                        "primary_location": {"license": "cc-by"}},
                 "10.1234/doi": {"doi": "https://doi.org/10.1234/DOI", "type": "article",
                                 "primary_location": {"license": "cc-by-nc-nd"}},
                 "10.48550/arxiv.2401.00001": {"doi": "https://doi.org/10.48550/arxiv.2401.00001",
                                               "type": "preprint", "primary_location": {}},
                 "10.1234/own": {"doi": "https://doi.org/10.1234/own", "type": "article",
                                 "primary_location": {"license": "public-domain"}}}
        return [known[v] for v in values if v in known]

    monkeypatch.setattr(licences, "_ask", ask)
    result = licences.lookup(db, None, "key", report=lambda line: None)
    assert [name for name, _ in asked] == ["openalex", "doi"]
    assert licence_of(db, key=by_id) == "cc-by" and licence_of(db, key=by_doi) == "cc-by-nc-nd"
    assert licence_of(db, key=arxiv) is None and licence_of(db, key=unknown) is None
    assert licence_of(db, key=other) == "public-domain"  # asked again by its own DOI
    assert licence_of(db, key=nameless) is None  # nothing to ask by: read, no licence
    assert result["found"] == 4 and result["not known"] == 1 and result["no identifier"] == 1
    assert result["another version"] == 1 and result["requests"] == 2


def test_the_upload_reader_asks_once_and_survives_an_unreachable_source(db, monkeypatch):
    key = items.insert(db, {"itemType": "journalArticle", "title": "A paper", "DOI": "10.1234/x"},
                       "user_activity")
    db.commit()
    calls = []

    def down(session, api_key, name, values):
        calls.append(values)
        raise OSError("no route")

    monkeypatch.setattr(licences, "_ask", down)
    read = licences.reader(None, "key")
    read(db, key)
    assert calls and licence_of(db, key=key) == access.NOT_READ  # unread counts as closed
    monkeypatch.setattr(licences, "_ask", lambda s, k, name, values: [
        {"doi": "https://doi.org/10.1234/x", "type": "article", "primary_location": {"license": "cc-by"}}])
    read(db, key)
    assert access.is_open(db, key)
    monkeypatch.setattr(licences, "_ask", down)
    read(db, key)  # read already: nothing is asked
    assert len(calls) == 1


# --- the rule without a member ----------------------------------------------------


def test_a_caller_that_names_no_member_reads_open_full_texts_only(db):
    member = db.execute("INSERT INTO members (issuer, subject) VALUES ('i', 's') RETURNING id"
                        ).fetchone()["id"]
    keys = [items.insert(db, {"itemType": "journalArticle", "title": f"Paper {n}"}, "surveillance")
            for n in range(2)]
    for key in keys:
        db.execute("UPDATE items SET has_extractions = true WHERE key = %s", (key,))
        db.execute("INSERT INTO passages (item, idx, part, text) VALUES (%s, 0, 'body', %s)",
                   (key, "Echo chambers form when people only read like-minded news."))
    access.record_licence(db, keys[0], "cc-by")
    access.record_possession(db, keys[1], member, "upload")
    embed_pending_passages(db, FakeEmbedder())
    db.commit()

    def found(reader):
        reply = retrieval.search_passages(db, FakeEmbedder(), "echo chambers", member=reader)
        db.commit()  # the reader is named for one transaction only
        return sorted(p["item"] for p in reply["passages"])

    assert found(None) == [keys[0]]
    assert found(member) == sorted(keys)
    assert found(None) == [keys[0]]  # the member named before does not linger
    assert retrieval.item(db, keys[1])["extractions"] == "closed"
    assert retrieval.item(db, keys[1], member)["extractions"] == "yours"


# --- extractions held before the rule (migration 0014) -----------------------------


def test_the_migration_credits_recorded_uploaders_and_seeded_extractions(db):
    from scriptorium_server import db as database

    def member(name):
        return db.execute("INSERT INTO members (issuer, subject) VALUES ('i', %s) RETURNING id",
                          (name,)).fetchone()["id"]

    ada, grace = member("ada"), member("grace")
    uploaded = items.insert(db, {"itemType": "journalArticle", "title": "Uploaded by Ada"},
                            "user_activity", grace)   # looked up by Grace, PDF from Ada
    seeded = items.insert(db, {"itemType": "journalArticle", "title": "Seeded, PDF not arrived"},
                          "user_activity", ada)
    surveilled = items.insert(db, {"itemType": "journalArticle", "title": "Surveilled, text seeded"},
                             "surveillance")
    db.execute("UPDATE items SET has_extractions = true")
    db.execute("INSERT INTO reproductions (sha256, item, bytes, uploaded_by) VALUES ('s1', %s, 1, %s)",
               (uploaded, ada))
    db.execute("INSERT INTO reproductions (sha256, item, bytes) VALUES ('s2', %s, 1)", (surveilled,))
    sql = dict(database.migration_files())["0014_fulltext_access.sql"]
    for statement in sql.split(";"):  # the statements as written then, in today's names (0015)
        if "INSERT INTO fulltext_access" in statement:
            for then, now in (("fulltext_access", "possession"), ("has_fulltext", "has_extractions"),
                              ("FROM files", "FROM reproductions"), ("'pdf_upload'", "'user_activity'")):
                statement = statement.replace(then, now)
            db.execute(statement)
    rows = db.execute("SELECT item, member, how FROM possession ORDER BY how").fetchall()
    assert [(r["item"], r["member"], r["how"]) for r in rows] == [
        (seeded, ada, "seed"), (uploaded, ada, "upload")]  # Grace's lookup earns nothing


def test_the_worker_reads_the_licence_of_every_item_without_a_reading(db, monkeypatch):
    found = items.insert(db, {"itemType": "journalArticle", "title": "Open at OpenAlex",
                              "DOI": "10.1234/open"}, "user_activity")
    unknown = items.insert(db, {"itemType": "journalArticle", "title": "Unknown to OpenAlex",
                                "DOI": "10.1234/unknown"}, "user_activity")
    nameless = items.insert(db, {"itemType": "journalArticle", "title": "No identifier"},
                            "user_activity")
    db.commit()
    monkeypatch.setattr(licences, "_ask", lambda s, k, name, values: [
        {"id": "https://openalex.org/W9", "doi": "https://doi.org/10.1234/open",
         "type": "article", "primary_location": {"license": "cc-by"}}])
    assert licences.read_pending(db, None, "key") == 3
    assert access.is_open(db, found)
    assert all(access.licence_read(db, key) and not access.is_open(db, key)
               for key in (unknown, nameless))
    assert licences.read_pending(db, None, "key") == 0  # every item has a reading now


def test_an_unreachable_source_leaves_items_unread_for_the_next_look(db, monkeypatch):
    key = items.insert(db, {"itemType": "journalArticle", "title": "Waiting",
                            "DOI": "10.1234/waiting"}, "user_activity")
    db.commit()

    def down(session, api_key, name, values):
        raise RuntimeError("rate-limited")

    monkeypatch.setattr(licences, "_ask", down)
    assert licences.read_pending(db, None, "key") == 0
    assert not access.licence_read(db, key)


def test_an_item_that_only_another_version_answers_for_is_read_once(db, monkeypatch):
    """Its OpenAlex ID is a preprint's and it has no DOI to ask by: it gets
    a reading without a licence, so the worker does not ask for it again."""
    key = items.insert(db, {"itemType": "journalArticle", "title": "Known by its preprint"},
                       "user_activity")
    db.execute("UPDATE items SET openalex_id = 'W5' WHERE key = %s", (key,))
    db.commit()
    asked = []

    def ask(session, api_key, name, values):
        asked.append(name)
        return [{"id": "https://openalex.org/W5", "type": "preprint",
                 "primary_location": {"license": "cc-by"}}]

    monkeypatch.setattr(licences, "_ask", ask)
    assert licences.read_pending(db, None, "key") == 1
    assert access.licence_read(db, key) and not access.is_open(db, key)
    assert licences.read_pending(db, None, "key") == 0 and asked == ["openalex"]


def test_the_open_licences_are_the_institutions_policy(db):
    key = items.insert(db, {"itemType": "journalArticle", "title": "Non-commercial, no derivatives",
                            "DOI": "10.1234/ncnd"}, "surveillance")
    db.execute("UPDATE items SET has_extractions = true WHERE key = %s", (key,))
    access.record_licence(db, key, "cc-by-nc-nd")
    db.commit()

    def readable():
        access.as_reader(db, None)
        return db.execute(f"SELECT {access.READABLE} AS r FROM items i WHERE i.key = %s",
                          (key,)).fetchone()["r"]

    try:
        assert access.is_open(db, key) and readable()
        access.configure(lambda: access.Policy(open_licences=("cc-by",)))  # the policy narrows: the licence stays, the item closes
        assert not access.is_open(db, key) and not readable()
        assert access.state(db, key, None) == {"licence": "cc-by-nc-nd", "extractions": "closed"}
        access.configure(lambda: access.Policy(open_licences=()))
        assert not readable()
    finally:
        access.configure(access.Policy)


def test_nothing_is_readable_where_no_reader_was_named(db):
    key = items.insert(db, {"itemType": "journalArticle", "title": "Open", "DOI": "10.1234/o"}, "surveillance")
    db.execute("UPDATE items SET has_extractions = true WHERE key = %s", (key,))
    access.record_licence(db, key, "cc-by")
    db.commit()
    assert not db.execute(f"SELECT {access.READABLE} AS r FROM items i WHERE i.key = %s",
                          (key,)).fetchone()["r"]


def _three(db):
    """An open item, a closed one Ada possesses, and a closed one nobody does; each
    with an abstract and extractions."""
    ada = db.execute("INSERT INTO members (issuer, subject) VALUES ('i', 'ada') RETURNING id").fetchone()["id"]
    keys = [items.insert(db, {"itemType": "journalArticle", "title": f"Paper {n}",
                              "abstractNote": f"Abstract {n}", "DOI": f"10.1234/p{n}"}, "surveillance")
            for n in range(3)]
    db.execute("UPDATE items SET has_extractions = true")
    access.record_licence(db, keys[0], "cc-by")
    access.record_possession(db, keys[1], ada, "upload")
    db.commit()
    return ada, keys


def _seen(db, member, keys):
    return [(retrieval.item(db, key, member)["abstract"], retrieval.item(db, key, member)["extractions"])
            for key in keys]


def test_each_layer_is_open_or_closed_by_its_own_setting(db):
    ada, keys = _three(db)
    try:
        access.configure(lambda: access.Policy(metadata="open", extractions="closed"))
        assert _seen(db, ada, keys) == [("Abstract 0", "open"), ("Abstract 1", "yours"),
                                        ("Abstract 2", "closed")]
        assert _seen(db, None, keys)[1] == ("Abstract 1", "closed")
        access.configure(lambda: access.Policy(metadata="closed", extractions="closed"))
        assert [a for a, _ in _seen(db, ada, keys)] == ["Abstract 0", "Abstract 1", None]
        assert [a for a, _ in _seen(db, None, keys)] == ["Abstract 0", None, None]
        assert retrieval.item(db, keys[2], ada)["title"] == "Paper 2"  # identity is always given
        entries = retrieval.bibtex(db, keys, "biblatex", abstracts=True, member=ada)["bibtex"]
        assert "Abstract 1" in entries and "Abstract 2" not in entries
        access.configure(lambda: access.Policy(metadata="closed", extractions="open"))
        assert [e for _, e in _seen(db, None, keys)] == ["open", "open", "open"]
        assert [a for a, _ in _seen(db, None, keys)] == ["Abstract 0", None, None]
    finally:
        access.configure(access.Policy)


def test_a_reproduction_goes_by_its_own_setting(db):
    ada, keys = _three(db)
    try:
        access.configure(lambda: access.Policy(extractions="open", reproductions="closed"))
        assert [access.may_receive_reproduction(db, k, ada) for k in keys] == [True, True, False]
        assert [access.may_receive_reproduction(db, k, None) for k in keys] == [True, False, False]
        access.configure(lambda: access.Policy(reproductions="open"))
        assert all(access.may_receive_reproduction(db, k, None) for k in keys)
    finally:
        access.configure(access.Policy)
