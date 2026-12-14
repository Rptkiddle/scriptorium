"""The registries: a DOI at Crossref, an arXiv ID at DataCite, as items."""

import pytest
import requests

from scriptorium_server.sources import apis, crossref
from scriptorium_server.sources.crossref import RegistryUnavailable, fetch

WORK = {"DOI": "10.1000/J.1", "type": "journal-article", "title": ["Echo <i>Chambers</i>"],
        "author": [{"given": "Ada", "family": "Lovelace"}, {"name": "A Consortium"}],
        "issued": {"date-parts": [[2025, 3, 4]]}, "container-title": ["Journal of Tests"],
        "volume": "12", "issue": "3", "page": "1-20", "ISSN": ["1234-5678"],
        "abstract": "<jats:p>What we found.</jats:p>", "publisher": "Test Press",
        "relation": {"has-preprint": [{"id-type": "doi", "id": "10.31235/osf.io/abcde"}]}}
DATACITE = {"data": {"attributes": {
    "titles": [{"title": "Attention Is All You Need"}], "publicationYear": 2017,
    "creators": [{"givenName": "Ashish", "familyName": "Vaswani"}, {"name": "Google Brain"}],
    "descriptions": [{"descriptionType": "Abstract", "description": "The dominant\nmodels."}]}}}


class Session:
    def __init__(self, status=200, body=None, error=None):
        self.status, self.body, self.error, self.urls = status, body, error, []

    def request(self, method, url, **kwargs):
        self.urls.append(url)
        if self.error:
            raise self.error
        response = requests.Response()
        response.status_code = self.status
        response.json = lambda: self.body
        return response


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(apis.time, "sleep", lambda _: None)


def test_a_doi_known_to_crossref_becomes_an_item_with_its_relations():
    session = Session(body={"message": WORK})
    record, relation = fetch("doi", "10.1000/J.1", session)
    assert session.urls == ["https://api.crossref.org/works/10.1000/j.1"]
    assert record["itemType"] == "journalArticle" and record["title"] == "Echo Chambers"
    assert record["creators"] == [{"creatorType": "author", "firstName": "Ada", "lastName": "Lovelace"}]
    assert (record["date"], record["DOI"], record["volume"], record["pages"]) == (
        "2025-03-04", "10.1000/j.1", "12", "1-20")
    assert record["abstractNote"] == "What we found." and record["publicationTitle"] == "Journal of Tests"
    assert relation == WORK["relation"]


def test_an_arxiv_id_is_asked_of_datacite():
    session = Session(body=DATACITE)
    record, relation = fetch("arxiv", "1706.03762", session)
    assert session.urls == ["https://api.datacite.org/dois/10.48550/arxiv.1706.03762"]
    assert record == {
        "itemType": "preprint", "source": "DataCite",
        "title": "Attention Is All You Need", "date": "2017",
        "creators": [{"creatorType": "author", "firstName": "Ashish", "lastName": "Vaswani"},
                     {"creatorType": "author", "name": "Google Brain"}],
        "abstractNote": "The dominant models.", "repository": "arXiv",
        "archiveID": "arXiv:1706.03762", "DOI": "10.48550/arXiv.1706.03762",
        "url": "https://arxiv.org/abs/1706.03762"}
    assert relation is None


def test_an_identifier_the_registry_does_not_know_gives_none():
    assert fetch("doi", "10.1000/nowhere", Session(status=404)) is None
    assert fetch("arxiv", "9999.99999", Session(status=404)) is None
    assert fetch("doi", "10.1000/untitled", Session(body={"message": {"DOI": "10.1000/untitled"}})) is None


def test_an_unreachable_registry_is_said_to_be_unreachable():
    with pytest.raises(RegistryUnavailable):
        fetch("doi", "10.1000/j.1", Session(error=requests.ConnectionError("no route")))
    with pytest.raises(RegistryUnavailable):
        fetch("doi", "10.1000/j.1", Session(status=503))


def test_crossref_types_map_to_item_types():
    def kind(crossref_type):
        return crossref.crossref_record_to_item({**WORK, "type": crossref_type}, {})["itemType"]

    assert [kind(t) for t in ("proceedings-article", "posted-content", "book-chapter",
                              "dissertation", "report", "peer-review", "standard")] == [
        "conferencePaper", "preprint", "bookSection", "thesis", "report", "peerReview", "standard"]


def test_the_sources_own_type_is_kept_with_the_record():
    record, _ = fetch("doi", "10.1000/d.1", Session(body={"message": {**WORK, "type": "dissertation"}}))
    assert record["itemType"] == "thesis"
    assert record["source"] == "Crossref" and record["sourceType"] == "dissertation"


@pytest.mark.parametrize("crossref_type", ["book-chapter", "book", "component", "dataset", "other"])
def test_a_type_that_is_not_admitted_is_refused_and_named(crossref_type):
    session = Session(body={"message": {**WORK, "type": crossref_type}})
    with pytest.raises(crossref.NotAdmitted, match=crossref_type):
        fetch("doi", "10.1000/x.1", session, admitted=crossref.DEFAULT_ADMITTED)


def test_the_admitted_types_are_the_callers_to_name():
    chapter = Session(body={"message": {**WORK, "type": "book-chapter"}})
    record, _ = fetch("doi", "10.1000/c.1", chapter, admitted=("book-chapter",))
    assert record["itemType"] == "bookSection"
    with pytest.raises(crossref.NotAdmitted):
        fetch("doi", "10.1000/j.1", Session(body={"message": WORK}), admitted=("book-chapter",))
    with pytest.raises(crossref.NotAdmitted, match="preprints"):
        fetch("arxiv", "1706.03762", Session(), admitted=("journal-article",))
    with pytest.raises(crossref.NotAdmitted):  # a type with no item type is never admissible
        fetch("doi", "10.1000/x.1", Session(body={"message": {**WORK, "type": "component"}}),
              admitted=("component",))


WJDS = {"data": {"attributes": {
    "titles": [{"title": "Communicative Feedback Loops in the Digital Society"}],
    "publicationYear": 2024, "publisher": {"name": "Weizenbaum Institute"},
    "dates": [{"date": "2024-05-27", "dateType": "Issued"}],
    "types": {"resourceTypeGeneral": "JournalArticle"},
    "creators": [{"name": "Trilling, Damian", "givenName": "Damian", "familyName": "Trilling"}],
    "descriptions": [{"descriptionType": "Abstract", "description": "A feedback-loop\nperspective."}],
    "container": {"type": "Series", "identifier": "2748-5625", "identifierType": "ISSN",
                  "title": "Weizenbaum Journal of the Digital Society", "volume": "4",
                  "issue": "2"}}}}


class TwoRegistries:
    """Crossref does not know the DOI; DataCite answers with `body`."""

    def __init__(self, body):
        self.body, self.urls = body, []

    def request(self, method, url, **kwargs):
        self.urls.append(url)
        response = requests.Response()
        at_datacite = "datacite" in url and self.body is not None
        response.status_code = 200 if at_datacite else 404
        response.json = lambda: self.body if at_datacite else {}
        return response


def test_a_doi_crossref_does_not_know_is_asked_of_datacite():
    session = TwoRegistries(WJDS)
    record, relation = fetch("doi", "10.34669/WI.WJDS/4.2.4", session)
    assert session.urls == ["https://api.crossref.org/works/10.34669/wi.wjds/4.2.4",
                            "https://api.datacite.org/dois/10.34669/wi.wjds/4.2.4"]
    assert relation is None
    assert record["itemType"] == "journalArticle"
    assert (record["source"], record["sourceType"]) == ("DataCite", "JournalArticle")
    assert record["title"] == "Communicative Feedback Loops in the Digital Society"
    assert record["creators"] == [{"creatorType": "author", "firstName": "Damian",
                                   "lastName": "Trilling"}]
    assert (record["date"], record["DOI"], record["volume"], record["issue"], record["ISSN"]) == (
        "2024-05-27", "10.34669/wi.wjds/4.2.4", "4", "2", "2748-5625")
    assert record["publicationTitle"] == "Weizenbaum Journal of the Digital Society"
    assert record["abstractNote"] == "A feedback-loop perspective."


def test_a_doi_no_registry_knows_gives_none():
    assert fetch("doi", "10.9999/none", TwoRegistries(None)) is None


@pytest.mark.parametrize("general", ["Dataset", "Software", "Text", None])
def test_a_datacite_type_that_is_not_a_publication_type_is_refused_and_named(general):
    body = {"data": {"attributes": {"titles": [{"title": "A Thing"}],
                                    "types": {"resourceTypeGeneral": general}}}}
    with pytest.raises(crossref.NotAdmitted, match=f"DataCite type {general or 'not given'}"):
        fetch("doi", "10.5281/zenodo.1", TwoRegistries(body))


def test_a_datacite_record_follows_the_admitted_types():
    with pytest.raises(crossref.NotAdmitted):
        fetch("doi", "10.34669/WI.WJDS/4.2.4", TwoRegistries(WJDS), admitted=("report",))
    body = {"data": {"attributes": {"titles": [{"title": "A Book"}],
                                    "types": {"resourceTypeGeneral": "Book"}}}}
    with pytest.raises(crossref.NotAdmitted):
        fetch("doi", "10.5281/zenodo.2", TwoRegistries(body),
              admitted=crossref.DEFAULT_ADMITTED)
