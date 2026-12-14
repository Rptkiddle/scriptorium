"""Crossref and DataCite as registries: an identifier's record, in the item
form the rest of the server uses (Zotero's field names).

fetch() is what a lookup of an identifier not held calls: a DOI is asked of
Crossref, and of DataCite when Crossref does not know it (some journals,
institutes and repositories register their DOIs there); an arXiv ID is asked
of DataCite, where arXiv registers its DOIs. The record a registry returns
is the verification: an identifier that does not resolve there is not
admitted.
"""

import re

import requests

from scriptorium_server.identity import norm_doi
from scriptorium_server.sources.apis import (
    CROSSREF,
    http_session,
    mailto,
    request_json,
    strip_jats,
)

DATACITE = "https://api.datacite.org"


class RegistryUnavailable(RuntimeError):
    """The registry could not be reached or did not answer properly."""


_HTML = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    return _HTML.sub("", strip_jats(text or ""))


# Crossref work type -> the item type it is held as. A type that is not
# named here is never admitted: nothing is relabelled as something else.
# Crossref's own type name is kept with the item (its sourceType).
_ITEM_TYPES = {
    "journal-article": "journalArticle",
    "proceedings-article": "conferencePaper",
    "posted-content": "preprint",
    "report": "report", "report-component": "report",
    "dissertation": "thesis",
    "peer-review": "peerReview",
    "standard": "standard",
    "book-chapter": "bookSection", "book-part": "bookSection", "book-section": "bookSection",
    "book-track": "bookSection", "reference-entry": "bookSection",
    "book": "book", "monograph": "book", "edited-book": "book", "reference-book": "book",
    "book-series": "book", "book-set": "book",
}
ADMISSIBLE = tuple(_ITEM_TYPES)  # the Crossref types the setting collection.admitted_types may name
# The setting's value where none is set: articles, conference papers,
# preprints, reports, dissertations, peer reviews and standards.
DEFAULT_ADMITTED = ("journal-article", "proceedings-article", "posted-content", "report",
                    "report-component", "dissertation", "peer-review", "standard")


# DataCite's general resource type -> the Crossref type it counts as, so that
# one setting (collection.admitted_types) decides for both registries. A
# general type that is not named here (Dataset, Software, Text, ...) is never
# admitted. DataCite's own type name is kept with the item (its sourceType).
_DATACITE_TYPES = {
    "JournalArticle": "journal-article",
    "ConferencePaper": "proceedings-article",
    "Preprint": "posted-content",
    "Report": "report",
    "Dissertation": "dissertation",
    "PeerReview": "peer-review",
    "Standard": "standard",
    "BookChapter": "book-chapter",
    "Book": "book",
}
_DATE = re.compile(r"\d{4}(-\d{2}){0,2}$")


class NotAdmitted(ValueError):
    """The publication is of a kind the collection does not admit; the
    message says so in words a member can read."""


def item_types(admitted=None) -> set[str]:
    """The item types the admitted Crossref types (default: every
    admissible one) are held as."""
    return {_ITEM_TYPES[t] for t in (ADMISSIBLE if admitted is None else admitted)
            if t in _ITEM_TYPES}


# Each type's venue field for Crossref's container-title.
_CONTAINER_FIELD = {
    "journalArticle": "publicationTitle", "conferencePaper": "proceedingsTitle",
    "preprint": "repository", "bookSection": "bookTitle",
}
# Fields each type accepts (Zotero 10 schema, /api/itemTypeFields); Zotero
# rejects an item carrying a field its type lacks.
_COMMON = {"title", "abstractNote", "date", "DOI", "url", "citationKey", "extra"}
_ALLOWED = {
    "journalArticle": _COMMON | {"publicationTitle", "volume", "issue", "pages", "ISSN"},
    "conferencePaper": _COMMON | {"proceedingsTitle", "conferenceName", "publisher",
                                  "volume", "issue", "pages", "ISBN", "ISSN"},
    "preprint": _COMMON | {"repository", "archiveID"},
    "bookSection": _COMMON | {"bookTitle", "publisher", "volume", "pages", "ISBN", "ISSN"},
    "book": _COMMON | {"publisher", "volume", "ISBN", "ISSN"},
    "report": _COMMON | {"publisher", "pages"},
    "thesis": _COMMON | {"publisher"},
    "peerReview": _COMMON | {"publisher"},
    "standard": _COMMON | {"publisher"},
}


def _fallback_creators(authors) -> list[dict]:
    """The caller's authors (a list of names, or one comma-joined string) as
    Zotero creators, split into first and last name where possible."""
    names = authors if isinstance(authors, list) else (
        [n for n in (authors or "").split(", ") if n] if authors else [])
    creators = []
    for n in names:
        n = str(n).strip()
        if not n or n.lower() in ("et al.", "et al"):
            continue
        first, _, last = n.rpartition(" ")
        creators.append({"creatorType": "author", "firstName": first, "lastName": last}
                        if first else {"creatorType": "author", "name": n})
    return creators


def crossref_record_to_item(record: dict | None, fallback: dict) -> dict:
    """Map a Crossref work record to Zotero item JSON of the matching type
    (journal article, conference paper, preprint, book section, book). Missing
    fields fall back to the caller's own metadata (title, authors as a list
    or comma-joined string, abstract, venue, year). The caller's item_type,
    when given, overrides the type Crossref implies (Crossref files some
    conference papers as journal articles or book chapters), and its
    conference_name fills conferenceName where Crossref has no event. Only
    fields the type accepts are set; a DOI the type cannot hold goes to
    Extra."""
    w = record or {}
    item_type = fallback.get("item_type") or _ITEM_TYPES.get(w.get("type", ""), "journalArticle")
    creators = [
        {"creatorType": "author", "firstName": a.get("given", ""), "lastName": a["family"]}
        for a in w.get("author", []) if a.get("family")
    ] or _fallback_creators(fallback.get("authors"))
    parts = (w.get("issued") or {}).get("date-parts", [[None]])[0]
    date = "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts) if p is not None)
    doi = norm_doi(w.get("DOI") or fallback.get("doi", ""))
    container = (w.get("container-title") or [fallback.get("venue", "")])[0]
    publisher = w.get("publisher", "")
    if item_type == "preprint":
        container = ((w.get("institution") or [{}])[0].get("name")
                     or container or publisher)
    fields = {
        "title": _clean((w.get("title") or [fallback.get("title", "")])[0]),
        # Cleaned before the fallback: some publishers deposit an empty
        # "<jats:p/>", which is not an abstract.
        "abstractNote": _clean(w.get("abstract", "")) or _clean(fallback.get("abstract", "")),
        "volume": w.get("volume", ""),
        "issue": w.get("issue", ""),
        "pages": w.get("page", ""),
        "date": date or str(fallback.get("year", "")),
        "DOI": doi,
        "ISSN": ", ".join(w.get("ISSN", [])[:2]),
        "ISBN": ", ".join(w.get("ISBN", [])[:2]),
        "publisher": publisher,
        "conferenceName": ((w.get("event") or {}).get("name", "")
                           or fallback.get("conference_name", "")),
        "url": f"https://doi.org/{doi}",
        "extra": "",
    }
    if item_type in _CONTAINER_FIELD:
        fields[_CONTAINER_FIELD[item_type]] = container
    allowed = _ALLOWED[item_type]
    item = {"itemType": item_type, "creators": creators, "tags": []}
    item |= {k: v for k, v in fields.items() if k in allowed}
    for k in ("volume", "issue", "pages", "ISSN", "ISBN", "publisher", "conferenceName"):
        if k in item and not item[k]:
            del item[k]
    if "DOI" not in allowed and doi:
        item["extra"] = f"DOI: {doi}"
    if w.get("type"):  # the source's own classification, kept as given
        item |= {"source": "Crossref", "sourceType": w["type"]}
    return item


def _datacite_creators(attributes: dict) -> list[dict]:
    creators = []
    for c in attributes.get("creators") or []:
        if c.get("familyName"):
            creators.append({"creatorType": "author", "firstName": c.get("givenName", ""),
                             "lastName": c["familyName"]})
        elif c.get("name"):
            creators.append({"creatorType": "author", "name": c["name"]})
    return creators


def _datacite_abstract(attributes: dict) -> str:
    abstract = next((d.get("description", "") for d in attributes.get("descriptions") or []
                     if d.get("descriptionType") == "Abstract"), "")
    return " ".join(_clean(abstract).split())


def datacite_record_to_item(doi: str, attributes: dict) -> dict:
    """A DataCite record of a DOI as an item of the type its general
    resource type counts as. The caller has checked that the type is one
    of _DATACITE_TYPES."""
    general = (attributes.get("types") or {}).get("resourceTypeGeneral")
    container = attributes.get("container") or {}
    issued = next((str(d.get("date", "")) for d in attributes.get("dates") or []
                   if d.get("dateType") == "Issued"), "")
    year = attributes.get("publicationYear")
    publisher = attributes.get("publisher") or ""
    if isinstance(publisher, dict):
        publisher = publisher.get("name", "")
    first, last = container.get("firstPage", ""), container.get("lastPage", "")
    work = {
        "type": _DATACITE_TYPES[general],
        "title": [((attributes.get("titles") or [{}])[0]).get("title", "")],
        "DOI": doi,
        "container-title": [container["title"]] if container.get("title") else [],
        "volume": container.get("volume", ""),
        "issue": container.get("issue", ""),
        "page": f"{first}-{last}" if first and last else first,
        "ISSN": ([container["identifier"]] if container.get("identifierType") == "ISSN"
                 and container.get("identifier") else []),
        "publisher": publisher,
    }
    item = crossref_record_to_item(work, {"doi": doi})
    item |= {"creators": _datacite_creators(attributes),
             "abstractNote": _datacite_abstract(attributes),
             "date": issued if _DATE.match(issued) else (str(year) if year else ""),
             "source": "DataCite", "sourceType": general}
    return item


def datacite_arxiv_to_item(arxiv_id: str, attributes: dict) -> dict:
    """An arXiv preprint's DataCite record as a preprint item."""
    creators = _datacite_creators(attributes)
    year = attributes.get("publicationYear")
    return {
        "itemType": "preprint",
        "source": "DataCite",
        **({"sourceType": general} if (general := (attributes.get("types") or {})
                                       .get("resourceTypeGeneral")) else {}),
        "title": _clean(((attributes.get("titles") or [{}])[0]).get("title", "")),
        "creators": creators,
        "abstractNote": _datacite_abstract(attributes),
        "date": str(year) if year else "",
        "repository": "arXiv",
        "archiveID": f"arXiv:{arxiv_id}",
        "DOI": f"10.48550/arXiv.{arxiv_id}",
        "url": f"https://arxiv.org/abs/{arxiv_id}",
    }


def fetch(kind: str, value: str, session: requests.Session | None = None,
          admitted=None) -> tuple[dict, dict | None] | None:
    """(record, relation links) for a DOI ("doi") or arXiv ID ("arxiv"), or
    None when no registry knows it. A DOI is asked of Crossref and, when
    Crossref does not know it, of DataCite. `admitted` names the Crossref
    types the collection admits (the setting collection.admitted_types;
    default: every admissible type); NotAdmitted for a publication of any
    other type, an arXiv preprint counting as posted-content and a DataCite
    record as the Crossref type its general resource type stands for.
    RegistryUnavailable when the registry cannot be reached."""
    session = session or http_session("lookup")
    admitted = ADMISSIBLE if admitted is None else admitted
    try:
        if kind == "arxiv":
            if "posted-content" not in admitted:
                raise NotAdmitted("Scriptorium does not admit preprints (Crossref type"
                                  " posted-content)")
            reply = request_json(session, "GET", f"{DATACITE}/dois/10.48550/arxiv.{value}",
                                 not_found={}, attempts=2)
            attributes = (reply.get("data") or {}).get("attributes")
            return (datacite_arxiv_to_item(value, attributes), None) if attributes else None
        doi = norm_doi(value)
        reply = request_json(session, "GET", f"{CROSSREF}/works/{doi}",
                             params=mailto(), not_found={}, attempts=2)
        work = reply.get("message")
        attributes = None
        if not work:
            reply = request_json(session, "GET", f"{DATACITE}/dois/{doi}",
                                 not_found={}, attempts=2)
            attributes = (reply.get("data") or {}).get("attributes")
    except (requests.RequestException, RuntimeError) as exc:
        raise RegistryUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if attributes:
        if not _clean(((attributes.get("titles") or [{}])[0]).get("title", "")):
            return None
        general = (attributes.get("types") or {}).get("resourceTypeGeneral")
        counts_as = _DATACITE_TYPES.get(general)
        if counts_as not in admitted or counts_as not in _ITEM_TYPES:
            raise NotAdmitted("Scriptorium does not admit this kind of publication (DataCite"
                              f" type {general or 'not given'})")
        return datacite_record_to_item(doi, attributes), None
    if not work or not _clean((work.get("title") or [""])[0]):
        return None
    if work.get("type") not in admitted or work.get("type") not in _ITEM_TYPES:
        raise NotAdmitted("Scriptorium does not admit this kind of publication (Crossref type"
                          f" {work.get('type') or 'not given'})")
    item = crossref_record_to_item(work, {"doi": value})
    return (item, work.get("relation") or None) if item.get("title") else None

