"""Exchanging content with a member's own tools by file: reading a .bib
file a member brings, and writing one of the member's collections out as
a file (.bib, or a table that keeps the order of a history).

A .bib file is read only for what names a publication exactly: each
entry's DOI or arXiv ID. The items themselves come from the registry, by
the same lookup as any other (retrieval.lookup), so what a member's file
says about a paper never enters the collection unchecked. An entry without
such an identifier is reported, not added.
"""

import csv
import io
import re

import psycopg

from scriptorium_server import collections as member_collections
from scriptorium_server import retrieval
from scriptorium_server.identity import classify

EXPORT_FORMATS = ("biblatex", "bibtex", "csv")
_ENTRY = re.compile(r"@\s*([A-Za-z]+)\s*[{(]")
_SKIPPED_TYPES = {"comment", "string", "preamble"}
_FIELD = re.compile(r"\s*([A-Za-z][\w-]*)\s*=\s*")


def _entry_bodies(text: str):
    """(type, body) of each entry: the text between an entry's outer braces."""
    position = 0
    while (match := _ENTRY.search(text, position)) is not None:
        opened, close = text[match.end() - 1], "}" if text[match.end() - 1] == "{" else ")"
        depth, i = 1, match.end()
        while i < len(text) and depth:
            depth += (text[i] == opened) - (text[i] == close)
            i += 1
        yield match.group(1).lower(), text[match.end():i - 1]
        position = i


def _value(body: str, start: int) -> tuple[str, int]:
    """The field value that starts at `start` and where it ends: in braces,
    in quotes, or a bare word or number."""
    if start < len(body) and body[start] == "{":
        depth, i = 1, start + 1
        while i < len(body) and depth:
            depth += (body[i] == "{") - (body[i] == "}")
            i += 1
        return body[start + 1:i - 1], i
    if start < len(body) and body[start] == '"':
        depth, i = 0, start + 1
        while i < len(body) and not (body[i] == '"' and depth == 0):
            depth += (body[i] == "{") - (body[i] == "}")
            i += 1
        return body[start + 1:i], i + 1
    end = body.find(",", start)
    end = len(body) if end < 0 else end
    return body[start:end].strip(), end


def entries(text: str) -> list[dict]:
    """The entries of a .bib file: {"key", "fields"} each, field names in
    lower case, values with their outer braces or quotes removed."""
    found = []
    for kind, body in _entry_bodies(text):
        if kind in _SKIPPED_TYPES:
            continue
        key, _, rest = body.partition(",")
        fields, position = {}, 0
        while (match := _FIELD.match(rest, position)) is not None:
            value, position = _value(rest, match.end())
            fields[match.group(1).lower()] = " ".join(value.replace("{", "").replace("}", "").split())
            comma = rest.find(",", position)
            if comma < 0:
                break
            position = comma + 1
        found.append({"key": key.strip(), "fields": fields})
    return found


def identifier(fields: dict) -> str | None:
    """The DOI or arXiv ID an entry names, from the fields that hold one
    (doi; eprint of an arXiv entry; a link to doi.org or arxiv.org); None
    when it names none."""
    candidates = [fields.get("doi", "")]
    archive = (fields.get("archiveprefix") or fields.get("eprinttype") or "").lower()
    if archive == "arxiv" and fields.get("eprint"):
        candidates.append("arXiv:" + fields["eprint"])
    candidates += [fields.get("url", ""), fields.get("eprint", ""), fields.get("note", "")]
    for candidate in candidates:
        if candidate and classify(candidate)[0] in ("doi", "arxiv"):
            return candidate
    return None


def import_bib(conn: psycopg.Connection, text: str, member: int, registry, most: int) -> dict:
    """Look up every entry of a .bib file that names a DOI or arXiv ID, as
    retrieval.lookup does (an identifier not held is fetched from the
    registry, verified and added): {"entries", "found": [item keys],
    "added", "not_found": [...], "without_identifier": [...]}. ValueError
    for a file with more than `most` entries or none."""
    read = entries(text)
    if not read:
        raise ValueError("no entries found: is this the text of a .bib file?")
    if len(read) > most:
        raise ValueError(f"the file has {len(read)} entries; the most one import may hold is"
                         f" {most} (the server's limit per request). Send it in parts.")
    named = [(e, identifier(e["fields"])) for e in read]
    wanted = list(dict.fromkeys(i for _, i in named if i))
    results = retrieval.lookup(conn, wanted, member, registry)["results"] if wanted else []
    by_input = {r["input"]: r for r in results}
    found, added, not_found = [], 0, []
    for entry, ident in named:
        if not ident:
            continue
        result = by_input[ident]
        if result.get("found") and result.get("items"):
            found.append(result["items"][0]["key"])
            added += "added" in (result.get("note") or "")
        else:
            not_found.append({"entry": entry["key"], "identifier": ident,
                              "why": result.get("note") or "not known to the registry"})
    return {"entries": len(read), "found": list(dict.fromkeys(found)), "added": added,
            "not_found": not_found,
            "without_identifier": [
                {"entry": e["key"], "title": e["fields"].get("title", "")[:120]}
                for e, i in named if not i]}


def collection_file(conn: psycopg.Connection, member: int, collection: str | int,
                    fmt: str) -> tuple[str, str, str]:
    """One of the member's collections as a file: (file name, media type,
    text). biblatex or bibtex: its items' entries, in the collection's
    order. csv: one row per item with its rank (for a history), keys,
    title, authors, year, venue and DOI."""
    if fmt not in EXPORT_FORMATS:
        raise member_collections.Invalid(f"format must be one of {', '.join(EXPORT_FORMATS)}")
    row = member_collections.find(conn, member, collection)
    page = member_collections.ordered_keys(conn, row["id"], 1_000_000, 0)
    keys = [p["item"] for p in page]
    slug = re.sub(r"[^a-z0-9]+", "-", str(row["name"]).lower()).strip("-")[:50] or "collection"
    if fmt != "csv":
        text = retrieval.bibtex(conn, keys, fmt, False)["bibtex"] if keys else ""
        return f"{slug}.bib", "application/x-bibtex; charset=utf-8", text + "\n"
    items = retrieval.list_items(conn, {"item_keys": keys}, len(keys), 0, "added", [
        "key", "citation_key", "title", "authors", "year", "venue", "doi"])["items"] if keys else []
    by_key = {item["key"]: item for item in items}
    out = io.StringIO()
    sheet = csv.writer(out)
    sheet.writerow(["rank", "key", "citation_key", "title", "authors", "year", "venue", "doi"])
    for p in page:
        item = by_key.get(p["item"])
        if item is not None:
            sheet.writerow([p["rank"] if p["rank"] is not None else "", item["key"],
                            item.get("citation_key") or "", item.get("title") or "",
                            "; ".join(item.get("authors") or []), item.get("year") or "",
                            item.get("venue") or "", item.get("doi") or ""])
    return f"{slug}.csv", "text/csv; charset=utf-8", out.getvalue()
