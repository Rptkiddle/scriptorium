"""Who may have what of an item.

An item has three layers, and each has a setting with two values:

- Metadata (metadata.access). Title, authors, venue, year, identifiers
  and licence are facts and go to every member; the setting decides the
  abstract (ABSTRACT).
- Extractions (extractions.access): what is extracted from the
  publication's text, passages and their vectors (READABLE).
- Reproductions (reproductions.access): copies of the publication itself,
  such as its PDF (may_receive_reproduction). Whether the server keeps
  and hands out reproductions at all are settings of their own.

"open" gives the layer to every member. "closed" gives it by entitlement:
to every member when the publication carries an open licence, and
otherwise only to a member who has demonstrated possession of it.

An open licence is one the setting licences.open names, as the source
records it for the publication's primary location (table item_licences).
The licence is kept with the item and never changed by the policy, so a
change of a setting takes effect at once and rewrites nothing. An item
whose licence has not been read counts as not open.

Demonstration of possession is one thing for all three layers: the member
uploaded a reproduction of the publication that passed the publication
check (extraction.py), recorded once per member and item in the table
`possession`. Nothing else demonstrates it.

The rules are SQL conditions on items as `i`. They read the member and
the policy from settings of the transaction, which as_reader() sets, so
the same text serves as a filter, a result field and a facet. Without a
reader, only what is open is given; in a transaction where as_reader()
was not called, nothing is.
"""

from collections.abc import Callable
from dataclasses import dataclass

import psycopg

# The setting licences.open where none is set: the Creative Commons
# licences and the public-domain dedication, as OpenAlex names them.
OPEN_LICENCES = ("cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd",
                 "public-domain")
NOT_READ = "not read"  # in place of a licence: the source was not asked
LAYERS = ("metadata", "extractions", "reproductions")


@dataclass(frozen=True)
class Policy:
    """The institution's policy: the licences that count as open, and
    "open" or "closed" for each layer."""
    open_licences: tuple[str, ...] = OPEN_LICENCES
    metadata: str = "open"
    extractions: str = "closed"
    reproductions: str = "closed"


_policy: list[Callable[[], Policy]] = [Policy]


def configure(policy: Callable[[], Policy]) -> None:
    """Give this module the function that returns the policy in force now
    (the settings, read when asked)."""
    _policy[0] = policy


def policy() -> Policy:
    return _policy[0]()


def open_licences() -> tuple[str, ...]:
    """The licences that count as open now."""
    return tuple(policy().open_licences)


_READER = "nullif(current_setting('scriptorium.reader', true), '')::bigint"
_OPEN = ("EXISTS (SELECT 1 FROM item_licences l WHERE l.item = i.key AND l.licence = ANY("
         "string_to_array(nullif(current_setting('scriptorium.open_licences', true), ''), ',')))")
_POSSESSED = f"EXISTS (SELECT 1 FROM possession a WHERE a.item = i.key AND a.member = {_READER})"


def _given(layer: str) -> str:
    """The condition under which a layer of item `i` is given to the reader."""
    return (f"(current_setting('scriptorium.{layer}_access', true) = 'open'"
            f" OR {_OPEN} OR {_POSSESSED})")


READABLE = f"(i.has_extractions AND {_given('extractions')})"
ABSTRACT = f"(CASE WHEN {_given('metadata')} THEN i.abstract END)"


def as_reader(conn: psycopg.Connection, member: int | None) -> None:
    """Name the member the rest of this transaction reads extractions as;
    None for no member (open extractions only)."""
    now = policy()
    conn.execute("SELECT set_config('scriptorium.reader', %s, true),"
                 " set_config('scriptorium.open_licences', %s, true),"
                 " set_config('scriptorium.metadata_access', %s, true),"
                 " set_config('scriptorium.extractions_access', %s, true),"
                 " set_config('scriptorium.reproductions_access', %s, true)",
                 ("" if member is None else str(int(member)), ",".join(now.open_licences),
                  now.metadata, now.extractions, now.reproductions))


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


def possesses(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether the member has demonstrated possession of the item's publication."""
    return member is not None and conn.execute(
        "SELECT 1 FROM possession WHERE item = %s AND member = %s",
        (key, member)).fetchone() is not None


def record_possession(conn: psycopg.Connection, key: str, member: int | None, how: str) -> None:
    """Record that the member demonstrated possession of the item's
    publication (how: "upload", "repeat upload" or "seed"); the first
    record stands."""
    if member is not None:
        conn.execute("INSERT INTO possession (item, member, how) VALUES (%s, %s, %s)"
                     " ON CONFLICT DO NOTHING", (key, member, how))


def entitled(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether a closed layer of the item is given to the member: the
    publication's licence is open, or the member demonstrated possession."""
    return is_open(conn, key) or possesses(conn, key, member)


def may_receive_reproduction(conn: psycopg.Connection, key: str, member: int | None) -> bool:
    """Whether a held reproduction of the item may go to the member
    (reproductions.access). Whether the server hands out reproductions at
    all is the setting reproductions.download, which the caller checks."""
    return policy().reproductions == "open" or entitled(conn, key, member)


def state(conn: psycopg.Connection, key: str, member: int | None) -> dict:
    """What an item's extractions are to a member: {"licence", "extractions"},
    extractions being "open" (given to every member), "yours" (the member
    demonstrated possession), "closed" (held; readable after the member
    uploads a reproduction of this publication) or None (none held)."""
    row = conn.execute(
        "SELECT i.has_extractions, l.licence FROM items i LEFT JOIN item_licences l ON l.item = i.key"
        " WHERE i.key = %s", (key,)).fetchone()
    if row is None or not row["has_extractions"]:
        return {"licence": row["licence"] if row else None, "extractions": None}
    if policy().extractions == "open" or row["licence"] in open_licences():
        return {"licence": row["licence"], "extractions": "open"}
    return {"licence": row["licence"],
            "extractions": "yours" if possesses(conn, key, member) else "closed"}
