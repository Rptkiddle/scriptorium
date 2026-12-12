"""OpenAlex as the source of surveillance: record form, surveillance rules, paging."""

from scriptorium_server.sources import openalex

WORK = {
    "id": "https://openalex.org/W123",
    "doi": "https://doi.org/10.1093/JOC/JQAB001",
    "title": "Algorithmic  news curation",
    "publication_date": "2022-03-01",
    "publication_year": 2022,
    "type": "article",
    "language": "en",
    "is_retracted": False,
    "authorships": [{"author": {"display_name": "J. van Houten"},
                     "raw_author_name": "Jan van Houten"},
                    {"author": {"display_name": "Ada Lovelace"}},
                    {"author": {"display_name": "Plato"}}],
    "biblio": {"volume": "72", "issue": "2", "first_page": "101", "last_page": "120"},
    "primary_location": {"source": {"id": "https://openalex.org/S107737141",
                                    "display_name": "Journal of Communication",
                                    "issn": ["0021-9916", "1460-2466"]}},
    "abstract_inverted_index": {"News": [0], "matters.": [1]},
}


def test_to_record_maps_fields():
    r = openalex.to_record(WORK)
    assert r["itemType"] == "journalArticle"
    assert r["title"] == "Algorithmic news curation"
    assert r["DOI"] == "10.1093/joc/jqab001"
    assert r["date"] == "2022-03-01"
    assert r["publicationTitle"] == "Journal of Communication"
    assert (r["volume"], r["issue"], r["pages"]) == ("72", "2", "101-120")
    assert r["ISSN"] == "0021-9916, 1460-2466"
    assert r["abstractNote"] == "News matters."
    assert r["extra"] == "OpenAlex: W123"


def test_names_split_with_particles():
    creators = openalex.to_record(WORK)["creators"]
    assert creators[0] == {"creatorType": "author", "firstName": "Jan",
                           "lastName": "van Houten"}
    assert creators[1]["lastName"] == "Lovelace"
    assert creators[2] == {"creatorType": "author", "name": "Plato"}


def test_rules():
    assert openalex.rule(WORK) is None
    assert openalex.rule({**WORK, "type": "review"}) is None
    assert openalex.rule({**WORK, "type": "conference-paper"}) is None
    assert openalex.rule({**WORK, "type": "software-paper"}) is None
    assert openalex.rule({**WORK, "type": "peer-review"}) == "type: peer-review"
    assert openalex.rule({**WORK, "type": "editorial"}) == "type: editorial"
    assert openalex.rule({**WORK, "type": "book-review"}) == "type: book-review"
    assert openalex.rule({**WORK, "is_retracted": True}) == "retracted"
    assert openalex.rule({**WORK, "language": "de"}) == "language: de"


def test_a_social_science_only_venue_admits_papers_of_that_domain():
    def topic(domain):
        return {**WORK, "primary_topic": {"domain": {"display_name": domain}}}
    assert openalex.rule(topic("Social Sciences"), {"needs_filter": True}) is None
    assert openalex.rule(topic("Health Sciences"), {"needs_filter": True}) == "domain: Health Sciences"
    assert openalex.rule(WORK, {"needs_filter": True}) == "domain: none"
    assert openalex.rule(topic("Health Sciences")) is None  # other venues are taken whole
    assert openalex.rule({**topic("Social Sciences"), "type": "editorial"},
                         {"needs_filter": True}) == "type: editorial"


def test_a_preprint_venue_admits_preprints_and_only_its_named_subjects():
    def topic(field, subfield, name="A Field"):
        return {**WORK, "type": "preprint", "primary_topic": {
            "field": {"id": f"https://openalex.org/fields/{field}", "display_name": name},
            "subfield": {"id": f"https://openalex.org/subfields/{subfield}"}}}
    server = {"category": "Preprints", "subjects": ["33", "1702", "2613"]}
    assert openalex.rule({**WORK, "type": "preprint"}) == "type: preprint"  # not in a journal
    assert openalex.rule({**WORK, "type": "preprint"}, {"category": "Preprints"}) is None
    assert openalex.rule(WORK, {"category": "Preprints"}) is None  # an article there stays admitted
    assert openalex.rule(topic(33, 3312), server) is None           # a named field, any subfield
    assert openalex.rule(topic(17, 1702), server) is None           # a named subfield
    assert openalex.rule(topic(26, 2613), server) is None           # the exception inside a field left out
    assert openalex.rule(topic(17, 1703, "Computer Science"), server) == "subject: Computer Science"
    assert openalex.rule(topic(26, 2608, "Mathematics"), server) == "subject: Mathematics"
    assert openalex.rule({**WORK, "type": "preprint"}, server) == "subject: none"  # no topic
    assert openalex.rule({**topic(33, 3312), "language": "id"}, server) == "language: id"


def test_a_work_of_a_preprint_server_is_a_preprint():
    server = {"name": "arXiv", "category": "Preprints"}
    work = {**WORK, "type": "preprint", "doi": "https://doi.org/10.48550/arXiv.2604.19887"}
    r = openalex.to_record(work, server)
    assert (r["itemType"], r["repository"]) == ("preprint", "arXiv")
    assert r["archiveID"] == "arXiv:2604.19887" and r["DOI"].lower() == "10.48550/arxiv.2604.19887"
    assert not {"publicationTitle", "volume", "issue", "pages", "ISSN"} & set(r)
    other = openalex.to_record({**WORK, "type": "preprint"}, {"name": "SSRN", "category": "Preprints"})
    assert other["repository"] == "SSRN" and "archiveID" not in other
    page = {**WORK, "doi": None, "primary_location": {"landing_page_url": "https://osf.io/abcde"}}
    bare = openalex.to_record(page, {"name": "OSF Preprints", "category": "Preprints"})
    assert "DOI" not in bare and bare["url"] == "https://osf.io/abcde"


def test_book_review_signs():
    assert openalex.book_review_signs(WORK) == []
    priced = {**WORK, "title": "The Algorithm. Cambridge: MIT Press, 2021. 320 pp. $35.00"}
    assert "title" in openalex.book_review_signs(priced)
    short = {**WORK, "abstract_inverted_index": None,
             "biblio": {"first_page": "5", "last_page": "6"}}
    assert openalex.book_review_signs(short) == ["short, no abstract"]


def test_works_pages_until_cursor_runs_out(monkeypatch):
    pages = [{"meta": {"count": 3, "next_cursor": "c2"}, "results": [WORK, WORK]},
             {"meta": {"count": 3, "next_cursor": None}, "results": [WORK]}]
    sent = []

    def fake(session, method, url, params=None, **kw):
        sent.append(dict(params))
        return pages[len(sent) - 1]

    monkeypatch.setattr(openalex, "request_json", fake)
    metas = []
    got = list(openalex.works(None, "S1", "2020-01-01", api_key="k", on_page=metas.append))
    assert len(got) == 3 and len(metas) == 2
    assert sent[0]["cursor"] == "*" and sent[1]["cursor"] == "c2"
    assert sent[0]["filter"] == "primary_location.source.id:S1,from_publication_date:2020-01-01"
    assert sent[0]["api_key"] == "k"


def test_a_work_of_a_proceedings_venue_is_a_conference_paper():
    venue = {"name": "Conference on Tests (CoT)", "category": "Proceedings"}
    r = openalex.to_record({**WORK, "type": "conference-paper"}, venue)
    assert r["itemType"] == "conferencePaper"
    assert r["proceedingsTitle"] == "Conference on Tests (CoT)"  # the venue's name, not OpenAlex's
    assert "publicationTitle" not in r and "issue" not in r and "ISSN" not in r
    assert (r["volume"], r["pages"], r["DOI"]) == ("72", "101-120", "10.1093/joc/jqab001")


def test_a_work_of_a_journal_stays_an_article_under_the_venues_name():
    r = openalex.to_record({**WORK, "type": "conference-paper"}, {"name": "J Comm", "category": "Journals"})
    assert r["itemType"] == "journalArticle" and r["publicationTitle"] == "J Comm"
    assert r["issue"] == "2" and "proceedingsTitle" not in r


def test_a_name_written_family_first_is_split_at_its_comma():
    assert openalex.split_name("van Ginneken, Bram") == {
        "creatorType": "author", "firstName": "Bram", "lastName": "van Ginneken"}
    assert openalex.split_name("Lee,  Hongki")["lastName"] == "Lee"
    assert openalex.split_name("Bram van Ginneken")["lastName"] == "van Ginneken"  # unchanged
    assert openalex.split_name("Smith, John, Jr.")["lastName"] == "Jr."  # two commas: left as before
