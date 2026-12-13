"""The extractions layer: storing an item's passages, whatever source and
format they came from, with the record of where they came from.

Every route that makes extractions ends here: a member's upload
(extraction.py), the retrieval after surveillance and the loading of
prepared texts (acquisition.py). store() replaces the item's passages and
writes the item's row in `extractions`: the source, the source's
identifier of the copy, the format, the version of the work in OpenAlex's
terms (submittedVersion, acceptedVersion, publishedVersion; None when the
source does not say) and the licence the source states for that copy.

Which copy an item keeps (takes()): an item without extractions takes
any; extractions made from a member's upload are never replaced by a
retrieved copy; a retrieved copy is replaced only by a retrieved copy of
a later version (a published version over a manuscript, an accepted
manuscript over a submitted one).

Who may read an item's extractions is not decided here: access.py.
"""

from collections.abc import Iterable

import psycopg

from scriptorium_server.passages import Passage

VERSIONS = ("submittedVersion", "acceptedVersion", "publishedVersion")  # earliest first


def _rank(version: str | None) -> int:
    return VERSIONS.index(version) if version in VERSIONS else -1


def takes(held: dict | None, version: str | None) -> bool:
    """Whether an item whose extractions record is `held` (None: it has no
    extractions) takes a retrieved copy of this version."""
    if held is None:
        return True
    return held["source"] != "upload" and _rank(version) > _rank(held["version"])


def record(conn: psycopg.Connection, key: str) -> dict | None:
    """The item's extractions record, or None."""
    return conn.execute("SELECT * FROM extractions WHERE item = %s", (key,)).fetchone()


def store(conn: psycopg.Connection, key: str, found: Iterable[Passage], *, source: str,
          format: str, source_id: str = "", version: str | None = None,
          copy_licence: str = "", vectors: dict[int, str] | None = None) -> int:
    """Replace the item's passages with `found` and record where they came
    from; returns how many were stored. `vectors` gives ready vectors (as
    halfvec text) by the passage's place; a passage without one is
    embedded later (embedding.embed_pending_passages), unless it is an
    artefact. Not committed here."""
    conn.execute("DELETE FROM passages WHERE item = %s", (key,))
    n = 0
    with conn.cursor().copy("COPY passages (item, idx, part, pages, section, text, embed_text,"
                            " artefact, embedding) FROM STDIN") as copy:
        for idx, p in enumerate(found):
            copy.write_row((key, idx, p.part, p.pages, p.section[:300], p.text,
                            p.embed_text if p.embed_text != p.text else None, p.artefact,
                            None if p.artefact or vectors is None else vectors.get(idx)))
            n += 1
    conn.execute(
        "INSERT INTO extractions (item, source, source_id, format, version, copy_licence)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (item) DO UPDATE SET"
        " source = EXCLUDED.source, source_id = EXCLUDED.source_id, format = EXCLUDED.format,"
        " version = EXCLUDED.version, copy_licence = EXCLUDED.copy_licence, obtained_at = now()",
        (key, source, source_id, format, version, copy_licence))
    conn.execute("UPDATE items SET has_extractions = true WHERE key = %s AND NOT has_extractions",
                 (key,))
    return n


def remove(conn: psycopg.Connection, key: str) -> None:
    """Take the item's extractions away (a source withdrew the copy). Not
    committed here."""
    conn.execute("DELETE FROM passages WHERE item = %s", (key,))
    conn.execute("DELETE FROM extractions WHERE item = %s", (key,))
    conn.execute("UPDATE items SET has_extractions = false WHERE key = %s", (key,))
