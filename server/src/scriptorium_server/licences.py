"""Reading the licence of items' publications from OpenAlex (access.py says
what a licence decides).

Every item's licence is read, whatever brought the item in. The
surveillance keeps each work's licence as it admits the work. This module
covers the rest: the worker asks OpenAlex for every item that has no
reading yet (read_pending: items a lookup, a .bib import or an upload
brought in), the extraction job asks at once for the item of an uploaded
PDF, and items held before licences were kept are read from the fetched
files or by asking OpenAlex. An item OpenAlex does not know, or one with
no identifier to ask by, is recorded as read without a licence, which
counts as closed.

A licence belongs to one copy of a publication. A work's licence is kept
with an item only when the work is the item's own publication: its DOI is
the item's, or the item has no DOI and the work is not a preprint of a
published item.
"""

import collections
import gzip
import json
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import requests

from scriptorium_server import access
from scriptorium_server.identity import classify
from scriptorium_server.sources import openalex
from scriptorium_server.sources.apis import OPENALEX, request_json

SELECT = "id,doi,type,primary_location"
PER_REQUEST = 50  # identifiers in one request: a longer address can be refused
_ARXIV_DOI = "10.48550/arxiv."


def _doi_of(work: dict) -> str:
    """A work's DOI as items hold DOIs: lower case, and without the version
    a preprint server adds to it ("10.31234/osf.io/abcde_v1"); an arXiv
    DOI in its unversioned form. "" when the work has none."""
    kind, value = classify(work.get("doi") or "")
    return value if kind == "doi" else _ARXIV_DOI + value if kind == "arxiv" else ""


def _item_doi(item: dict) -> str:
    return (item["doi"] or "").lower() or (
        _ARXIV_DOI + item["arxiv_id"].lower() if item.get("arxiv_id") else "")


def _own(work: dict, item: dict) -> bool:
    """Whether the work is the item's own publication, not another version."""
    work_doi, item_doi = _doi_of(work), _item_doi(item)
    if work_doi and item_doi:
        return work_doi == item_doi
    return not (work.get("type") == "preprint" and item["type"] != "preprint")


def _write(conn: psycopg.Connection, rows: list[tuple[str, str | None]]) -> int:
    """Keep licences for items that have none recorded; returns how many."""
    with conn.transaction():
        conn.execute("CREATE TEMP TABLE read_licences (item text, licence text) ON COMMIT DROP")
        with conn.cursor().copy("COPY read_licences (item, licence) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)
        written = conn.execute(
            "INSERT INTO item_licences (item, licence) SELECT DISTINCT ON (item) item, licence"
            " FROM read_licences ORDER BY item ON CONFLICT (item) DO NOTHING").rowcount
    conn.commit()
    return written


def from_files(conn: psycopg.Connection, folders: list[Path], report=print) -> dict:
    """Keep the licence of every held item whose work is in the fetched
    files (<folder>/<source_id>.jsonl.gz) and that has none recorded:
    {"files", "works", "matched", "written", "another version"}."""
    held = {r["openalex_id"]: r for r in conn.execute(
        "SELECT i.openalex_id, i.key, i.type, i.doi, i.arxiv_id FROM items i"
        " WHERE i.openalex_id IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key)")}
    conn.commit()
    counts: collections.Counter = collections.Counter()
    rows: list[tuple[str, str | None]] = []
    for folder in folders:
        for path in sorted(Path(folder).glob("*.jsonl.gz")):
            counts["files"] += 1
            with gzip.open(path, "rt", encoding="utf-8") as lines:
                for line in lines:
                    if not line.strip():
                        continue
                    work = json.loads(line)
                    counts["works"] += 1
                    item = held.get((work.get("id") or "").rsplit("/", 1)[-1])
                    if item is None:
                        continue
                    if not _own(work, item):
                        counts["another version"] += 1
                        continue
                    counts["matched"] += 1
                    rows.append((item["key"], openalex.licence(work)))
        report(f"{folder}: {counts['works']} works read, {counts['matched']} matched so far")
    counts["written"] = _write(conn, rows) if rows else 0
    return {name: counts[name] for name in ("files", "works", "matched", "written",
                                            "another version")}


def _ask(session: requests.Session, api_key: str, name: str, values: list[str]) -> list[dict]:
    params = {"filter": f"{name}:{'|'.join(values)}", "select": SELECT, "per_page": 100}
    if api_key:
        params["api_key"] = api_key
    return request_json(session, "GET", f"{OPENALEX}/works", params=params).get("results") or []


def _batches(values: list, size: int = PER_REQUEST) -> Iterator[list]:
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _safe(value: str) -> bool:
    """Whether an identifier can be named in a filter (its separators are , and |)."""
    return bool(value) and not any(ch in value for ch in ",|") and " " not in value


def lookup(conn: psycopg.Connection, session: requests.Session, api_key: str = "",
           items: list[dict] | None = None, report=print) -> dict:
    """Ask OpenAlex for the licence of items that have none recorded (all
    of them, or the given rows of key, type, doi, arxiv_id, openalex_id):
    by their OpenAlex ID, else their DOI, else their arXiv number. A work
    OpenAlex does not return, and an item with no identifier to ask by, is
    recorded as read, without a licence.
    {"asked", "found", "another version", "not known", "no identifier",
    "requests", "written"}."""
    if items is None:
        items = conn.execute(
            "SELECT i.key, i.type, i.doi, i.arxiv_id, i.openalex_id FROM items i"
            " WHERE NOT EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key)").fetchall()
        conn.commit()
    counts: collections.Counter = collections.Counter()
    by_id, by_doi = {}, {}
    no_identifier: list[tuple[str, str | None]] = []
    for item in items:
        doi = _item_doi(item)
        if item.get("openalex_id") and _safe(item["openalex_id"]):
            by_id[item["openalex_id"]] = item
        elif _safe(doi):
            by_doi[doi] = item
        else:
            counts["no identifier"] += 1
            no_identifier.append((item["key"], None))
    rows: list[tuple[str, str | None]] = no_identifier

    def take(group: dict, name: str, key_of: Callable[[dict], str]) -> None:
        for batch in _batches(list(group)):
            counts["requests"] += 1
            counts["asked"] += len(batch)
            answered = set()
            for work in _ask(session, api_key, name, batch):
                item = group.get(key_of(work))
                if item is None or item["key"] in answered:
                    continue
                answered.add(item["key"])
                if _own(work, item):
                    counts["found"] += 1
                    rows.append((item["key"], openalex.licence(work)))
                    continue
                counts["another version"] += 1
                # the item carries another version's OpenAlex ID: ask by its own DOI
                doi = (item["doi"] or "").lower()
                if name == "openalex" and _safe(doi):
                    by_doi[doi] = item
                else:  # nothing else to ask by: read, without a licence of its own
                    rows.append((item["key"], None))
            for value in batch:
                if group[value]["key"] not in answered:
                    counts["not known"] += 1
                    rows.append((group[value]["key"], None))
            if counts["requests"] % 20 == 0:
                report(f"{counts['asked']} asked, {counts['found']} found")

    take(by_id, "openalex", lambda w: (w.get("id") or "").rsplit("/", 1)[-1])
    take(by_doi, "doi", _doi_of)
    counts["written"] = _write(conn, rows) if rows else 0
    return {name: counts[name] for name in ("asked", "found", "another version", "not known",
                                            "no identifier", "requests", "written")}


PORTION = 500  # items the worker reads in one go (ten requests)


def read_pending(conn: psycopg.Connection, session: requests.Session, api_key: str = "",
                 limit: int = PORTION) -> int:
    """For the worker: ask OpenAlex for the licence of up to `limit` items
    that have no reading yet; returns how many readings were recorded.
    When OpenAlex cannot be reached nothing is recorded and 0 is returned,
    so the items are asked for again at the worker's next look. 0 always
    makes the worker wait before it looks again, whatever the reason."""
    items = conn.execute(
        "SELECT i.key, i.type, i.doi, i.arxiv_id, i.openalex_id FROM items i"
        " WHERE NOT EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key)"
        " LIMIT %s", (limit,)).fetchall()
    conn.commit()
    if not items:
        return 0
    try:
        return lookup(conn, session, api_key, items, report=lambda _line: None)["written"]
    except psycopg.Error:
        raise
    except Exception:  # noqa: BLE001 — the message may hold the key
        conn.rollback()
        return 0


def reader(session: requests.Session, api_key: str = "") -> Callable[[psycopg.Connection, str], None]:
    """For the extraction job: a function that reads one item's licence from
    OpenAlex when none is recorded. When OpenAlex cannot be reached the
    item stays unread, which counts as closed; `licences` on the host
    reads it later."""
    def read(conn: psycopg.Connection, key: str) -> None:
        if access.licence_read(conn, key):
            return
        item = conn.execute("SELECT key, type, doi, arxiv_id, openalex_id FROM items"
                            " WHERE key = %s", (key,)).fetchone()
        if item is None:
            return
        try:
            lookup(conn, session, api_key, [item], report=lambda _line: None)
        except psycopg.Error:
            raise
        except Exception:  # noqa: BLE001 — the message may hold the key
            conn.rollback()
    return read
