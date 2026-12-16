"""A user's history: their own searches and lookups, read from the usage log.

Every request a user's agent or browser makes is logged with its inputs and
the items it returned (auth.handle). A history entry is one such row of a
request that looks for items: a search by meaning, a search in full text, a
lookup, or a listing by filters. Listing the items of a collection, counting,
and a later page of a listing are not entries. A user sees their own rows
only. A user may export their history as one file, and may clear it: the
log rows of their searches, listings and lookups are then deleted, for good.
"""

import datetime
import json
from collections.abc import Iterator

import psycopg

KINDS = {"search/items": "search by meaning", "search/passages": "search in full text",
         "lookup": "lookup", "items": "list"}

# The usage_log rows (as `l`) that are history entries.
_ENTRY = """l.status = 200 AND (
    l.request IN ('search/items', 'search/passages', 'lookup')
    OR (l.request = 'items'
        AND coalesce((l.inputs ->> 'offset')::int, 0) = 0
        AND coalesce((l.inputs ->> 'count')::int, 20) > 0
        AND coalesce(l.inputs -> 'filters', '{}'::jsonb) - 'collections' - 'item_keys' <> '{}'::jsonb))"""
_RESULTS = ("jsonb_array_length(coalesce(l.reply -> 'ranking', l.reply -> 'passages',"
            " l.reply -> 'results', '[]'::jsonb))")


# The requests that look for items: what a history is made of, and what clearing deletes.
FINDING = ("search/items", "search/passages", "lookup", "items")


class NotFound(LookupError):
    """The user has no such history entry."""


def _asked(request: str, inputs: dict) -> str:
    """What was asked, in words: the query, the looked-up identifiers, or the
    words of a keyword filter."""
    if request == "lookup":
        return ", ".join(str(i) for i in inputs.get("inputs") or [])
    return str(inputs.get("query") or (inputs.get("filters") or {}).get("text") or "")


def _shown(row: dict) -> dict:
    inputs = row["inputs"] or {}
    filters = {k: v for k, v in (inputs.get("filters") or {}).items()
               if k != "text" or row["request"] != "items"}
    return {"entry": row["id"], "at": row["at"].isoformat(timespec="seconds"),
            "kind": KINDS[row["request"]], "asked": _asked(row["request"], inputs),
            "filters": filters, "results": row["results"],
            "route": row["client_version"], "agent": row["agent"]}


def listing(conn: psycopg.Connection, member: int, contains: str = "", count: int = 50,
            offset: int = 0) -> dict:
    """The user's history, newest first: {"total", "entries": [{"entry", "at",
    "kind", "asked", "filters", "results", "route", "agent"}]}. `contains`
    keeps the entries whose inputs hold the text."""
    where = f"l.member = %(member)s AND {_ENTRY} AND l.inputs::text ILIKE %(like)s"
    values = {"member": member, "like": f"%{contains.strip()}%", "count": count, "offset": offset}
    total = conn.execute(f"SELECT count(*) AS n FROM usage_log l WHERE {where}",
                         values).fetchone()["n"]
    rows = conn.execute(
        f"SELECT l.id, l.at, l.request, l.inputs, l.client_version, l.agent, {_RESULTS} AS results"
        f" FROM usage_log l WHERE {where} ORDER BY l.at DESC, l.id DESC"
        " LIMIT %(count)s OFFSET %(offset)s", values).fetchall()
    return {"total": total, "entries": [_shown(r) for r in rows]}


def entry(conn: psycopg.Connection, member: int, entry_id: int) -> dict:
    """One entry of the user's history with the keys of the items it returned,
    in their order, each once: the entry's fields and "keys"."""
    row = conn.execute(
        f"SELECT l.id, l.at, l.request, l.inputs, l.reply, l.client_version, l.agent,"
        f" {_RESULTS} AS results FROM usage_log l"
        f" WHERE l.id = %s AND l.member = %s AND {_ENTRY}", (entry_id, member)).fetchone()
    if row is None:
        raise NotFound(f"you have no history entry {entry_id}")
    reply = row["reply"] or {}
    if row["request"] == "search/passages":
        keys = [p.get("item") for p in reply.get("passages") or []]
    elif row["request"] == "lookup":
        keys = [i.get("key") for r in reply.get("results") or [] for i in r.get("items") or []]
    else:
        keys = [r.get("key") for r in reply.get("ranking") or []]
    return {**_shown(row), "keys": list(dict.fromkeys(k for k in keys if k))}


def export(conn: psycopg.Connection, member: int) -> Iterator[str]:
    """The user's whole history as the pieces of one JSON document:
    {"exported", "entries"}, the entries newest first. Each entry has what
    listing() gives, and with it "inputs", the request as it was made, and
    "returned", the reply as it was given: the items or paragraphs in their
    order, with the text the user was shown. The rows are read as they are
    written out, so a long history is never held whole."""
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    yield '{"exported": ' + json.dumps(now) + ', "entries": ['
    with conn.cursor(name="history_export") as rows:
        rows.execute(
            f"SELECT l.id, l.at, l.request, l.inputs, l.reply, l.client_version, l.agent,"
            f" {_RESULTS} AS results FROM usage_log l"
            f" WHERE l.member = %s AND {_ENTRY} ORDER BY l.at DESC, l.id DESC", (member,))
        for n, row in enumerate(rows):
            entry = {**_shown(row), "inputs": row["inputs"] or {}, "returned": row["reply"] or {}}
            yield ("," if n else "") + "\n" + json.dumps(entry, ensure_ascii=False)
    yield "\n]}\n"


def clear(conn: psycopg.Connection, member: int) -> dict:
    """Delete the user's history: every usage_log row of their searches,
    listings and lookups (all pages and counts of them too, which hold the
    same queries). Nothing brings them back. {"deleted": the number of rows}."""
    deleted = conn.execute("DELETE FROM usage_log WHERE member = %s AND request = ANY(%s)",
                           (member, list(FINDING))).rowcount
    return {"deleted": deleted}
