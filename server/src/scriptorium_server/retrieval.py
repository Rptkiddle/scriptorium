"""Retrieval: what the find and inspect requests return.

Every function takes a connection and plain inputs and returns a dict
ready to be sent. The caller says how many results, which fields and in
what order; nothing here keeps results between requests. No reply holds a
member's name or number: provenance is given by its kind only.

"Extractions" in a reply, a filter or a facet (has_extractions) means extractions
the asking member may read (access.READABLE): the functions that report it
take the member and read as that member.

Vector searches pass the query vector as a value, which is what lets the
database use its vector index, and scan the index on until enough rows pass
the filters. A search within given item keys (a set sent back by the
client) compares against every one of those items instead, so it is exact.
"""

import re
from collections.abc import Callable

import psycopg

from scriptorium_server import access
from scriptorium_server import items as collection
from scriptorium_server.embedding import Embedder, vector_literal
from scriptorium_server.identity import (PARTICLES, author_names, classify, given_agrees,
                                           query_name)
from scriptorium_server.sources.crossref import RegistryUnavailable

FILTERS = ("authors", "authors_all", "years", "year_from", "year_to", "venues", "publishers",
           "categories", "types", "has_extractions", "added_since", "provenance", "item_keys",
           "text", "text_in")
# Where the words of the `text` filter are looked for. The expressions are
# those of the indexes in migrations/0009_keyword_indexes.sql; "all" also
# takes items whose venue name holds the words. The venues are found first and
# given as a list, so that both halves of "all" are answered from an index.
_AUTHOR_WORDS = "to_tsvector('simple', i.creators)"
_VENUE_WORDS = ("i.venue_id = ANY(ARRAY(SELECT id FROM venues WHERE to_tsvector('simple', name)"
                " @@ websearch_to_tsquery('simple', %s)))")
KEYWORD_FIELDS = {
    "all": f"((i.tsv || {_AUTHOR_WORDS}) @@ websearch_to_tsquery('simple', %s) OR {_VENUE_WORDS})",
    "title": "to_tsvector('simple', i.title) @@ websearch_to_tsquery('simple', %s)",
    "abstract": "to_tsvector('simple', coalesce(i.abstract, '')) @@ websearch_to_tsquery('simple', %s)",
    "authors": f"{_AUTHOR_WORDS} @@ websearch_to_tsquery('simple', %s)",
    "venue": _VENUE_WORDS,
}
FIELDS = ("key", "citation_key", "type", "title", "authors", "year", "date", "venue",
          "publisher", "category", "doi", "arxiv_id", "abstract", "has_extractions", "provenance",
          "added_at", "preprints", "details")
DEFAULT_FIELDS = ("key", "citation_key", "type", "title", "authors", "year", "venue", "doi",
                  "has_extractions")
ORDERS = {"added": "i.added_at DESC, i.key",
          "year": "i.year DESC NULLS LAST, i.added_at DESC, i.key",
          "title": "i.title_norm, i.key"}
FACETS = {"year": "i.year::text", "venue": "v.name", "publisher": "i.publisher",
          "category": "i.category", "type": "i.type", "provenance": "i.provenance_kind",
          "has_extractions": f"{access.READABLE}::text"}
BIB_FORMATS = ("biblatex", "bibtex")
_FROM = "FROM items i LEFT JOIN venues v ON v.id = i.venue_id"


class BadRequest(ValueError):
    """The request cannot be served as asked; the message says why."""


# --- filters and fields --------------------------------------------------------


def _lower(values: list[str]) -> list[str]:
    return [str(v).strip().lower() for v in values]


# An author's words as stored at their place in the item's list: `first`
# from the given name, `last` from the surname field without the matched
# key and particles (a whole name is sometimes stored there).
_NAME_WORDS = """
    ARRAY(SELECT split_part(w, '-', 1) FROM regexp_split_to_table(lower(unaccent(
        coalesce(o.creators -> c.position ->> 'firstName', ''))), '[\\s.,;]+') w
        WHERE w <> '') AS first,
    ARRAY(SELECT w FROM regexp_split_to_table(lower(unaccent(coalesce(
        o.creators -> c.position ->> 'lastName', o.creators -> c.position ->> 'name', ''))),
        '[\\s.,;]+') w WHERE w <> '' AND w <> c.name_key AND w <> ALL(%s)) AS last"""
_AGREES = "left(w, 1) = left(q.given, 1) AND (length(w) = 1 OR length(q.given) = 1 OR w = q.given)"
_BY_NAME = f"""i.key IN (
    SELECT c.item FROM (SELECT key, lower(unaccent(given)) AS given
                        FROM unnest(%s::text[], %s::text[]) AS t(key, given)) q
    JOIN item_creators c ON c.name_key = q.key
    JOIN items o ON o.key = c.item
    CROSS JOIN LATERAL (SELECT {_NAME_WORDS}) n
    WHERE q.given = '' OR (n.first = '{{}}' AND n.last = '{{}}')
       OR EXISTS (SELECT 1 FROM unnest(n.first) w WHERE {_AGREES})
       OR EXISTS (SELECT 1 FROM unnest(n.last) w WHERE split_part(w, '-', 1) = q.given
                  OR (n.first = '{{}}' AND {_AGREES})))"""


def _by_author(names: list[tuple[str, str]]) -> tuple[str, list]:
    """The condition and values for items by any of `names` (identity.query_name
    pairs): by surname key, and by given name where a name carries one."""
    keys = [key for key, _ in names]
    if not any(given for _, given in names):
        return ("EXISTS (SELECT 1 FROM item_creators c WHERE c.item = i.key"
                " AND c.name_key = ANY(%s))"), [keys]
    return _BY_NAME, [keys, [given for _, given in names], sorted(PARTICLES)]


def where(filters: dict | None) -> tuple[str, list]:
    """The SQL condition (on items as `i`) and its values for a filters
    dict. Values within one filter match any; different filters must all
    hold. BadRequest for a filter that does not exist."""
    filters = {k: v for k, v in (filters or {}).items() if v is not None and v != []}
    if unknown := sorted(set(filters) - set(FILTERS)):
        raise BadRequest(f"unknown filter(s): {', '.join(unknown)}; the filters are"
                         f" {', '.join(FILTERS)}")
    sql, values = ["TRUE"], []
    for names in ([filters["authors"]] if "authors" in filters else []) + [
            [author] for author in filters.get("authors_all", [])]:
        condition, given = _by_author([query_name(name) for name in names])
        sql.append(condition)
        values.extend(given)
    simple = {"years": "i.year = ANY(%s)", "year_from": "i.year >= %s", "year_to": "i.year <= %s",
              "types": "i.type = ANY(%s)", "has_extractions": f"{access.READABLE} = %s",
              "added_since": "i.added_at >= %s::date", "provenance": "i.provenance_kind = ANY(%s)",
              "item_keys": "i.key = ANY(%s)"}
    for name, condition in simple.items():
        if name in filters:
            sql.append(condition)
            values.append(filters[name])
    lowered = {"venues": "i.venue_id IN (SELECT id FROM venues WHERE lower(name) = ANY(%s))",
               "publishers": "lower(i.publisher) = ANY(%s)",
               "categories": "lower(i.category) = ANY(%s)"}
    for name, condition in lowered.items():
        if name in filters:
            sql.append(condition)
            values.append(_lower(filters[name]))
    field = filters.get("text_in") or "all"
    if field not in KEYWORD_FIELDS:
        raise BadRequest(f"text_in must be one of {', '.join(KEYWORD_FIELDS)}")
    if (words := str(filters.get("text") or "").strip()):
        condition = KEYWORD_FIELDS[field]
        sql.append(condition)
        values += [words] * condition.count("%s")
    return " AND ".join(sql), values


def _fields(fields: list[str] | None) -> tuple[str, ...]:
    chosen = tuple(fields) if fields else DEFAULT_FIELDS
    if unknown := sorted(set(chosen) - set(FIELDS)):
        raise BadRequest(f"unknown field(s): {', '.join(unknown)}; the fields are"
                         f" {', '.join(FIELDS)}")
    return chosen


def _item(row: dict, fields: tuple[str, ...]) -> dict:
    """An items row (joined with its venue's name) as the chosen fields."""
    full = {
        "key": row["key"], "citation_key": row["citation_key"], "type": row["type"],
        "title": row["title"], "authors": author_names(row["creators"]), "year": row["year"],
        "date": row["date"], "venue": row["venue"], "publisher": row["publisher"],
        "category": row["category"], "doi": row["doi"], "arxiv_id": row["arxiv_id"],
        "abstract": row["abstract"], "has_extractions": row["has_extractions"],
        "provenance": row["provenance_kind"],
        "added_at": row["added_at"].date().isoformat(),
        "preprints": row["other_ids"], "details": row["data"],
    }
    return {name: full[name] for name in fields}


_COLUMNS = ("i.key, i.citation_key, i.type, i.title, i.creators, i.year, i.date, v.name AS venue,"
            f" i.publisher, i.category, i.doi, i.arxiv_id, {access.ABSTRACT} AS abstract, {access.READABLE} AS has_extractions,"
            " i.provenance_kind, i.added_at, i.other_ids, i.data")


# --- list, item, facets --------------------------------------------------------


def list_items(conn: psycopg.Connection, filters: dict | None = None, count: int = 20,
               offset: int = 0, order: str = "added", fields: list[str] | None = None,
               ranking: list | None = None, member: int | None = None) -> dict:
    """Items by filters only: {"total", "items"}. count=0 gives the total
    alone. `ranking`, when given, is filled with each returned item's key
    and rank, whatever fields the reply holds (for the usage log)."""
    if order not in ORDERS:
        raise BadRequest(f"order must be one of {', '.join(ORDERS)}")
    chosen = _fields(fields)
    condition, values = where(filters)
    access.as_reader(conn, member)
    total = conn.execute(f"SELECT count(*) AS n {_FROM} WHERE {condition}", values).fetchone()["n"]
    rows = conn.execute(f"SELECT {_COLUMNS} {_FROM} WHERE {condition} ORDER BY {ORDERS[order]}"
                        " LIMIT %s OFFSET %s", [*values, count, offset]).fetchall() if count else []
    if ranking is not None:
        ranking += [{"key": r["key"], "rank": offset + n} for n, r in enumerate(rows, 1)]
    return {"total": total, "items": [_item(r, chosen) for r in rows]}


def item(conn: psycopg.Connection, key: str, member: int | None = None) -> dict | None:
    """One item in full, by item key or citation key, with its licence,
    what its extractions are to the member ("open", "yours", "closed" or
    None), how many passages the member may read and whether its PDF is
    held; None when the item is not held."""
    access.as_reader(conn, member)
    row = conn.execute(f"SELECT {_COLUMNS} {_FROM} WHERE i.key = %s OR i.citation_key = %s"
                       " ORDER BY (i.key = %s) DESC LIMIT 1", (key, key, key)).fetchone()
    if row is None:
        return None
    extra = conn.execute(
        "SELECT (SELECT count(*) FROM passages WHERE item = %(k)s) AS passages,"
        " EXISTS (SELECT 1 FROM reproductions WHERE item = %(k)s) AS reproduction_held", {"k": row["key"]}).fetchone()
    state = access.state(conn, row["key"], member)
    if state["extractions"] not in ("open", "yours"):
        extra["passages"] = 0
    made = conn.execute("SELECT source, version FROM extractions WHERE item = %s",
                        (row["key"],)).fetchone()
    if made:  # which copy of the work the extractions were made from
        extra["extractions_source"], extra["extractions_version"] = made["source"], made["version"]
    return {**_item(row, FIELDS), "creators": row["creators"], **extra, **state}


def facets(conn: psycopg.Connection, field: str, filters: dict | None = None,
           contains: str = "", count: int = 50, member: int | None = None) -> dict:
    """The values a filter can take, with how many items have each, most
    frequent first: {"field", "values": [{"value", "items"}], "more"}."""
    condition, values = where(filters)
    access.as_reader(conn, member)
    if field == "author":
        sql = (f"SELECT c.name_key AS value, count(DISTINCT c.item) AS n {_FROM}"
               f" JOIN item_creators c ON c.item = i.key WHERE {condition}"
               " AND c.name_key LIKE %s GROUP BY 1")
    elif field in FACETS:
        sql = (f"SELECT {FACETS[field]} AS value, count(*) AS n {_FROM} WHERE {condition}"
               f" AND {FACETS[field]} IS NOT NULL AND lower({FACETS[field]}) LIKE %s GROUP BY 1")
    else:
        raise BadRequest(f"field must be one of {', '.join([*FACETS, 'author'])}")
    pattern = "%" + re.sub(r"([\\%_])", r"\\\1", contains.strip().lower()) + "%"
    rows = conn.execute(sql + " ORDER BY n DESC, value LIMIT %s",
                        [*values, pattern, count + 1]).fetchall()
    return {"field": field, "values": [{"value": r["value"], "items": r["n"]} for r in rows[:count]],
            "more": len(rows) > count}


AUTHOR_ROWS = 20000  # author entries read for one suggestion; a common surname has more


def author_suggestions(conn: psycopg.Connection, text: str, count: int = 8) -> dict:
    """Author names that complete what was typed, most items first:
    {"authors": [{"name", "items"}]}. The surname typed so far is matched
    from its start; a given name or initial typed with it must agree
    (identity.query_name). For a surname with more than AUTHOR_ROWS
    entries the counts are of the entries read."""
    key, given = query_name(text)
    if len(key) < 2:
        return {"authors": []}
    pattern = re.sub(r"([\\%_])", r"\\\1", key) + "%"
    rows = conn.execute(
        "SELECT first, last, count(*) AS n FROM ("
        " SELECT coalesce(o.creators -> c.position ->> 'firstName', '') AS first,"
        "        coalesce(o.creators -> c.position ->> 'lastName',"
        "                 o.creators -> c.position ->> 'name', '') AS last"
        " FROM item_creators c JOIN items o ON o.key = c.item"
        " WHERE c.name_key LIKE %s LIMIT %s) x GROUP BY first, last ORDER BY n DESC",
        (pattern, AUTHOR_ROWS)).fetchall()
    found: dict[str, int] = {}
    for row in rows:
        name = " ".join(f"{row['first']} {row['last']}".split())
        if name and given_agrees(given, row["first"]):
            found[name] = found.get(name, 0) + row["n"]
    best = sorted(found.items(), key=lambda pair: (-pair[1], pair[0]))[:count]
    return {"authors": [{"name": name, "items": n} for name, n in best]}


# --- the two searches ----------------------------------------------------------


def _use_index(conn: psycopg.Connection, count: int) -> None:
    """For this transaction: scan the vector index on until enough rows
    pass the filters, keeping exact order of distance."""
    conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
    conn.execute(f"SET LOCAL hnsw.ef_search = {min(max(int(count) * 2, 100), 1000)}")


def _phrase(phrase: str | None, column: str) -> tuple[str, list]:
    if not (phrase or "").strip():
        return "", []
    return f" AND {column} @@ phraseto_tsquery('simple', %s)", [phrase.strip()]


def search_items(conn: psycopg.Connection, embedder: Embedder, query: str,
                 filters: dict | None = None, count: int = 20,
                 fields: list[str] | None = None, phrase: str | None = None,
                 ranking: list | None = None, member: int | None = None) -> dict:
    """Items whose title and abstract are nearest the query, within the
    filters and, when given, holding the exact phrase: {"items"}, each with
    a "score" (cosine similarity, 1 = identical). `ranking`, when given, is
    filled with each returned item's key, rank and score, whatever fields
    the reply holds (for the usage log)."""
    if not (query or "").strip():
        raise BadRequest("a search needs a query")
    chosen = _fields(fields)
    condition, values = where(filters)
    keyword, keyword_values = _phrase(phrase, "i.tsv")
    vector = vector_literal(embedder.embed_query(query, "items"))
    condition += keyword + " AND i.embedding IS NOT NULL"
    values += keyword_values
    access.as_reader(conn, member)
    if (filters or {}).get("item_keys"):
        sql = (f"WITH chosen AS MATERIALIZED (SELECT {_COLUMNS}, i.embedding {_FROM}"
               f" WHERE {condition}) SELECT *, embedding <=> %s::halfvec AS distance"
               " FROM chosen ORDER BY distance LIMIT %s")
        rows = conn.execute(sql, [*values, vector, count]).fetchall()
    else:
        _use_index(conn, count)
        sql = (f"SELECT {_COLUMNS}, i.embedding <=> %s::halfvec AS distance {_FROM}"
               f" WHERE {condition} ORDER BY distance LIMIT %s")
        rows = conn.execute(sql, [vector, *values, count]).fetchall()
    if ranking is not None:
        ranking += [{"key": r["key"], "rank": n, "score": round(1 - r["distance"], 4)}
                    for n, r in enumerate(rows, 1)]
    return {"items": [{**_item(r, chosen), "score": round(1 - r["distance"], 4)} for r in rows]}


def search_passages(conn: psycopg.Connection, embedder: Embedder, query: str,
                    filters: dict | None = None, count: int = 10,
                    phrase: str | None = None, member: int | None = None) -> dict:
    """Passages of the extractions the member may read nearest the query,
    within the item filters and, when given, holding the exact phrase:
    {"passages"}, each with its text, part, pages, section heading, the
    version of the work it was extracted from, score and the item it
    belongs to."""
    if not (query or "").strip():
        raise BadRequest("a search needs a query")
    condition, values = where(filters)
    among, among_values = condition, list(values)  # the items searched, before the phrase
    keyword, keyword_values = _phrase(phrase, "p.tsv")
    vector = vector_literal(embedder.embed_query(query, "passages"))
    condition += keyword + f" AND p.embedding IS NOT NULL AND {access.READABLE}"
    access.as_reader(conn, member)
    values += keyword_values
    columns = ("p.item, p.idx, p.part, p.pages, p.section, p.text, i.citation_key, i.title,"
               " i.year, i.creators, i.type")
    source = "FROM passages p JOIN items i ON i.key = p.item"
    if (filters or {}).get("item_keys"):
        sql = (f"WITH chosen AS MATERIALIZED (SELECT {columns}, p.embedding {source}"
               f" WHERE {condition}) SELECT *, embedding <=> %s::halfvec AS distance"
               " FROM chosen ORDER BY distance LIMIT %s")
        rows = conn.execute(sql, [*values, vector, count]).fetchall()
    else:
        _use_index(conn, count)
        sql = (f"SELECT {columns}, p.embedding <=> %s::halfvec AS distance {source}"
               f" WHERE {condition} ORDER BY distance LIMIT %s")
        rows = conn.execute(sql, [vector, *values, count]).fetchall()
    if not rows:  # say why, so that "nothing to search" is not read as "nothing relevant"
        readable = conn.execute(
            f"SELECT EXISTS (SELECT 1 FROM items i WHERE {among} AND {access.READABLE}) AS any",
            among_values).fetchone()["any"]
        return {"passages": [], "note": (
            "No paragraph matched the query" + (" and the phrase" if keyword else "") + "."
            if readable else
            "Nothing to search: none of the items these filters select has extractions that"
            " this user may read. Call item on an item to see whether Scriptorium holds its"
            " extractions (closed) or holds none.")}
    versions = {v["item"]: v["version"] for v in conn.execute(
        "SELECT item, version FROM extractions WHERE item = ANY(%s)",
        (list({r["item"] for r in rows}),)).fetchall()} if rows else {}
    return {"passages": [{
        "item": r["item"], "passage": r["idx"], "part": r["part"], "pages": r["pages"],
        "section": r["section"], "version": versions.get(r["item"]),
        "text": r["text"], "score": round(1 - r["distance"], 4),
        "citation_key": r["citation_key"], "title": r["title"], "year": r["year"],
        "type": r["type"], "authors": author_names(r["creators"])} for r in rows]}


# --- lookup --------------------------------------------------------------------

Registry = Callable[[str, str], tuple[dict, dict | None] | None]


def _brief(conn: psycopg.Connection, key: str, member: int | None = None) -> dict:
    access.as_reader(conn, member)  # each time: an admission in between ends the transaction
    row = conn.execute(f"SELECT {_COLUMNS} {_FROM} WHERE i.key = %s", (key,)).fetchone()
    return _item(row, DEFAULT_FIELDS)


def lookup(conn: psycopg.Connection, inputs: list[str], member: int | None = None,
           registry: Registry | None = None) -> dict:
    """Exact lookups: {"results"}, one per input, in order. A DOI or arXiv
    ID finds the item that answers to it, as its own identifier or as a
    recorded preprint. One that is not held is asked of the registry and,
    when the registry knows it, admitted with provenance "user_activity". A
    title finds every item with that exact title (after normalisation)."""
    results = []
    for text in inputs:
        kind, value = classify(text)
        result: dict = {"input": text, "kind": kind, "found": False, "items": []}
        if kind == "title":
            rows = conn.execute("SELECT key FROM items WHERE title_norm = %s ORDER BY key",
                                (value,)).fetchall() if value else []
            result["items"] = [_brief(conn, r["key"], member) for r in rows]
            result["found"] = bool(rows)
        elif key := collection.holder(conn, [f"{kind}:{value}"]):
            held = _brief(conn, key, member)
            own = (held["doi"] or "").lower() == value or kind == "arxiv" and conn.execute(
                "SELECT 1 FROM items WHERE key = %s AND lower(arxiv_id) = %s", (key, value)).fetchone()
            result.update(found=True, items=[held])
            if not own:
                result["note"] = "held as the published version of this preprint"
        elif registry is None:
            result["note"] = "not held"
        else:
            try:
                known = registry(kind, value)
            except RegistryUnavailable:
                result["note"] = ("not held; the registry could not be reached, so nothing"
                                  " was added")
            except collection.NotAdmitted as exc:
                result["note"] = f"not held, and not added: {exc}"
            else:
                if known is None:
                    result["note"] = "not held, and the registry does not know this identifier"
                else:
                    record, relation = known
                    try:
                        key, created = collection.admit(conn, record, "user_activity", member,
                                                        relation=relation)
                    except collection.NotAdmitted as exc:
                        result["note"] = f"not held, and not added: {exc}"
                    else:
                        result.update(found=True, items=[_brief(conn, key, member)])
                        if created:  # not held before this lookup
                            result["added"] = True
                        result["note"] = ("added to Scriptorium from the registry" if created
                                          else "held as another version of this publication")
        results.append(result)
    return {"results": results}


# --- BibTeX --------------------------------------------------------------------

_ENTRY_TYPES = {"journalArticle": ("article", "article"),
                "conferencePaper": ("inproceedings", "inproceedings"),
                "preprint": ("online", "misc"), "book": ("book", "book"),
                "bookSection": ("incollection", "incollection"),
                "report": ("report", "techreport"), "thesis": ("thesis", "phdthesis")}
_CONTAINER = ("publicationTitle", "proceedingsTitle", "bookTitle")
_LATEX = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
          "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}",
          "^": r"\textasciicircum{}"}


def _tex(text) -> str:
    return "".join(_LATEX.get(ch, ch) for ch in " ".join(str(text).split()))


def _bib_names(creators: list[dict]) -> str:
    authors = [c for c in creators if c.get("creatorType", "author") == "author"] or creators
    names = []
    for c in authors:
        if c.get("lastName"):
            first = f", {_tex(c['firstName'])}" if c.get("firstName") else ""
            names.append(f"{_tex(c['lastName'])}{first}")
        elif c.get("name"):
            names.append("{" + _tex(c["name"]) + "}")
    return " and ".join(names)


def bib_entry(row: dict, fmt: str, abstract: bool) -> str:
    """One items row as a BibLaTeX or BibTeX entry, keyed by citation key."""
    data, biblatex = row["data"], fmt == "biblatex"
    entry_type = _ENTRY_TYPES.get(row["type"], ("misc", "misc"))[0 if biblatex else 1]
    container = next((data[f] for f in _CONTAINER if data.get(f)), "")
    fields = [("author", _bib_names(row["creators"])), ("title", "{" + _tex(row["title"]) + "}")]
    if container:
        name = ("journaltitle" if biblatex else "journal") if row["type"] == "journalArticle" \
            else "booktitle"
        fields.append((name, _tex(container)))
    if biblatex and row["date"]:
        fields.append(("date", _tex(row["date"])))
    elif row["year"]:
        fields.append(("year", str(row["year"])))
    for name, source in (("volume", "volume"), ("number", "issue"), ("publisher", "publisher")):
        if data.get(source):
            fields.append((name, _tex(data[source])))
    if data.get("pages"):
        fields.append(("pages", _tex(re.sub(r"\s*[-–—]+\s*", "--", str(data["pages"])))))
    if row["doi"]:
        fields.append(("doi", row["doi"]))
    if row["arxiv_id"]:
        fields += [("eprint", row["arxiv_id"]),
                   ("eprinttype" if biblatex else "archiveprefix", "arXiv")]
    if data.get("url") and not row["doi"]:
        fields.append(("url", data["url"]))
    if abstract and row["abstract"]:
        fields.append(("abstract", _tex(row["abstract"])))
    body = "".join(f"\t{name} = {{{value}}},\n" for name, value in fields if value)
    return f"@{entry_type}{{{row['citation_key'] or row['key']},\n{body}}}\n"


def bibtex(conn: psycopg.Connection, keys: list[str], fmt: str = "biblatex",
           abstracts: bool = False, member: int | None = None) -> dict:
    """Entries for the chosen items (item or citation keys), in the order
    asked: {"format", "entries", "bibtex", "missing"}. An abstract is
    included only where the member is given it (access.ABSTRACT)."""
    if fmt not in BIB_FORMATS:
        raise BadRequest(f"format must be one of {', '.join(BIB_FORMATS)}")
    keys = list(dict.fromkeys(keys))
    access.as_reader(conn, member)
    rows = conn.execute(f"SELECT i.*, {access.ABSTRACT} AS abstract_given FROM items i"
                        " WHERE i.key = ANY(%(k)s) OR i.citation_key = ANY(%(k)s)",
                        {"k": keys}).fetchall()
    rows = [{**r, "abstract": r["abstract_given"]} for r in rows]
    by_key = {r["key"]: r for r in rows} | {r["citation_key"]: r for r in rows if r["citation_key"]}
    found = [by_key[k] for k in keys if k in by_key]
    return {"format": fmt, "entries": len(found),
            "bibtex": "\n".join(bib_entry(r, fmt, abstracts) for r in found),
            "missing": [k for k in keys if k not in by_key]}


_SIZE: dict = {"at": 0.0, "value": None}
SIZE_KEPT = 600.0  # seconds a count of the collection is reused


def collection_size(conn: psycopg.Connection) -> dict:
    """The number of items, of each kind and with extractions. Counting
    reads every item, so a count is reused for SIZE_KEPT seconds."""
    import time

    if _SIZE["value"] is None or time.monotonic() - _SIZE["at"] > SIZE_KEPT:
        rows = conn.execute("SELECT type, count(*) AS n, count(*) FILTER (WHERE has_extractions)"
                            " AS e FROM items GROUP BY type ORDER BY n DESC").fetchall()
        _SIZE.update(at=time.monotonic(), value={
            "items": sum(r["n"] for r in rows), "extractions": sum(r["e"] for r in rows),
            "by_type": {r["type"]: r["n"] for r in rows}})
    return dict(_SIZE["value"])
