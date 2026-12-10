"""Who may read a full text.

A full text (an item's passages and its PDF) is open to every member when
the publication carries an open licence: a Creative Commons licence or a
public-domain dedication, as the source records it for the publication's
primary location (table item_licences). Every other full text is closed:
a member reads it only after uploading a PDF of that publication (table
fulltext_access). An item whose licence has not been read counts as closed.

The rule is one SQL condition, READABLE, on items as `i`. It reads the
member from a setting of the transaction, which as_reader() sets, so the
same text serves as a filter, a result field and a facet. Without a
reader, only open full texts are readable.
"""

import psycopg

OPEN_LICENCES = ("cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd",
                 "public-domain")
NOT_READ = "not read"  # in place of a licence: the source was not asked
_READER = "nullif(current_setting('scriptorium.reader', true), '')::bigint"
_OPEN = ("EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key AND l.licence IN ("
         + ", ".join(f"'{name}'" for name in OPEN_LICENCES) + "))")
_GRANTED = f"EXISTS (SELECT 1 FROM fulltext_access a WHERE a.item = i.key AND a.member = {_READER})"
READABLE = f"(i.has_fulltext AND ({_OPEN} OR {_GRANTED}))"


def as_reader(conn: psycopg.Connection, member: int | None) -> None:
    """Name the member the rest of this transaction reads full texts as;
    None for no member (open full texts only)."""
    conn.execute("SELECT set_config('scriptorium.reader', %s, true)",
                 ("" if member is None else str(int(member)),))


def record_licence(conn: psycopg.Connection, key: str, licence: str | None) -> None:
    """Keep the licence the source records for an item's publication (None:
    it records none), with the time it was read."""
    conn.execute("INSERT INTO item_licences (item, licence) VALUES (%s, %s)"
                 " ON CONFLICT (item) DO UPDATE SET licence = EXCLUDED.licence, read_at = now()",
                 (key, licence))


def licence_read(conn: psycopg.Connection, key: str) -> bool:
    return conn.execute("SELECT 1 FROM item_licences WHERE item = %s", (key,)).fetchone() is not None


def is_open(conn: psycopg.Connection, key: str) -> bool:
    """Whether the item's publication carries an open licence."""
    return conn.execute("SELECT 1 FROM item_licences WHERE item = %s AND licence = ANY(%s)",
                        (key, list(OPEN_LICENCES))).fetchone() is not None


def granted(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether the member earned access to the item's full text."""
    return member is not None and conn.execute(
        "SELECT 1 FROM fulltext_access WHERE item = %s AND member = %s",
        (key, member)).fetchone() is not None


def grant(conn: psycopg.Connection, key: str, member: int | None, how: str) -> None:
    """Give the member access to the item's full text; the first grant stands."""
    if member is not None:
        conn.execute("INSERT INTO fulltext_access (item, member, how) VALUES (%s, %s, %s)"
                     " ON CONFLICT DO NOTHING", (key, member, how))


def state(conn: psycopg.Connection, key: str, member: int | None) -> dict:
    """What an item's full text is to a member: {"licence", "fulltext"},
    fulltext being "open" (open licence), "yours" (the member uploaded a
    PDF of it), "closed" (held; readable after the member uploads a PDF of
    this publication) or None (no full text held)."""
    row = conn.execute(
        "SELECT i.has_fulltext, l.licence FROM items i LEFT JOIN item_licences l ON l.item = i.key"
        " WHERE i.key = %s", (key,)).fetchone()
    if row is None or not row["has_fulltext"]:
        return {"licence": row["licence"] if row else None, "fulltext": None}
    if row["licence"] in OPEN_LICENCES:
        return {"licence": row["licence"], "fulltext": "open"}
    return {"licence": row["licence"],
            "fulltext": "yours" if granted(conn, key, member) else "closed"}
