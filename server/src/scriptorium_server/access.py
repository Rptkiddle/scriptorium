"""Who may have what of an item.

An item has three layers, and each has its own rule:

- Metadata (title, authors, venue, abstract, licence): every member.
- Extractions (what is extracted from the publication's text: passages
  and their vectors): open to every member when the publication carries
  an open licence, as the source records it for the publication's
  primary location (table item_licences). All other extractions are
  closed: a member reads them only after uploading a reproduction of that
  publication (table extraction_access). An item whose licence has not
  been read counts as closed. The rule is READABLE.
- Reproductions (copies of the publication itself, such as its PDF):
  whether the server keeps them and whether it hands them out are
  settings of their own (reproductions.storage, reproductions.download).
  The rule for one member and one item is may_receive_reproduction().

The rule for one layer never reads the settings of another.

Which licences count as open is the institution's policy: the setting
licences.open, a list of licence names as the source gives them. The
licence itself is kept with the item and never changed by the policy, so
a change of the list takes effect at once and rewrites nothing.

The rule is one SQL condition, READABLE, on items as `i`. It reads the
member and the open licences from settings of the transaction, which
as_reader() sets, so the same text serves as a filter, a result field and
a facet. Without a reader, only open extractions are readable; in a
transaction where as_reader() was not called, none is.
"""

from collections.abc import Callable

import psycopg

# The setting's value where none is set: the Creative Commons licences and
# the public-domain dedication, as OpenAlex names them.
OPEN_LICENCES = ("cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd",
                 "public-domain")
NOT_READ = "not read"  # in place of a licence: the source was not asked
_policy: list[Callable[[], tuple[str, ...]]] = [lambda: OPEN_LICENCES]


def configure(open_licences: Callable[[], tuple[str, ...]]) -> None:
    """Give this module the function that returns the licences that count
    as open now (the setting licences.open, read when asked)."""
    _policy[0] = open_licences


def open_licences() -> tuple[str, ...]:
    """The licences that count as open now."""
    return tuple(_policy[0]())


_READER = "nullif(current_setting('scriptorium.reader', true), '')::bigint"
_OPEN = ("EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key AND l.licence = ANY("
         "string_to_array(nullif(current_setting('scriptorium.open_licences', true), ''), ',')))")
_GRANTED = f"EXISTS (SELECT 1 FROM extraction_access a WHERE a.item = i.key AND a.member = {_READER})"
READABLE = f"(i.has_extractions AND ({_OPEN} OR {_GRANTED}))"


def as_reader(conn: psycopg.Connection, member: int | None) -> None:
    """Name the member the rest of this transaction reads extractions as;
    None for no member (open extractions only)."""
    conn.execute("SELECT set_config('scriptorium.reader', %s, true),"
                 " set_config('scriptorium.open_licences', %s, true)",
                 ("" if member is None else str(int(member)), ",".join(open_licences())))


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
                        (key, list(open_licences()))).fetchone() is not None


def granted(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether the member earned access to the item's extractions."""
    return member is not None and conn.execute(
        "SELECT 1 FROM extraction_access WHERE item = %s AND member = %s",
        (key, member)).fetchone() is not None


def may_receive_reproduction(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether a held reproduction of the item may go to the member: its
    publication carries an open licence, or the member uploaded a
    reproduction of it. Whether the server hands out reproductions at all
    is the setting reproductions.download, which the caller checks."""
    return is_open(conn, key) or granted(conn, key, member)


def grant(conn: psycopg.Connection, key: str, member: int | None, how: str) -> None:
    """Give the member access to the item's extractions; the first grant stands."""
    if member is not None:
        conn.execute("INSERT INTO extraction_access (item, member, how) VALUES (%s, %s, %s)"
                     " ON CONFLICT DO NOTHING", (key, member, how))


def state(conn: psycopg.Connection, key: str, member: int | None) -> dict:
    """What an item's extractions are to a member: {"licence", "extractions"},
    extractions being "open" (open licence), "yours" (the member uploaded a
    PDF of it), "closed" (held; readable after the member uploads a PDF of
    this publication) or None (no extractions held)."""
    row = conn.execute(
        "SELECT i.has_extractions, l.licence FROM items i LEFT JOIN item_licences l ON l.item = i.key"
        " WHERE i.key = %s", (key,)).fetchone()
    if row is None or not row["has_extractions"]:
        return {"licence": row["licence"] if row else None, "extractions": None}
    if row["licence"] in open_licences():
        return {"licence": row["licence"], "extractions": "open"}
    return {"licence": row["licence"],
            "extractions": "yours" if granted(conn, key, member) else "closed"}
