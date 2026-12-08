"""Short-lived links that act for one member: the page on which a member
accepts the notice, the address an agent sends PDFs to, a file of results
to fetch.

A link holds a long random secret in its address and nothing else: whoever
has the address can use it, so a link lasts minutes, works a set number of
times, and does one thing only. The database keeps the secret's hash, never
the secret, and the usage log never holds a link (api.py leaves it out of
the logged reply).
"""

import hashlib
import secrets

import psycopg
from psycopg.types.json import Jsonb


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def make(conn: psycopg.Connection, kind: str, member: int, payload: dict | None = None,
         minutes: int = 15, uses: int = 1) -> str:
    """A new link of this kind for the member; returns its secret part.
    Links that have run out are removed on the way."""
    conn.execute("DELETE FROM links WHERE expires_at < now() - interval '1 day'")
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO links (token_hash, kind, member, payload, expires_at, uses_left)"
                 " VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s), %s)",
                 (_hash(token), kind, member, Jsonb(payload or {}), minutes, uses))
    return token


def find(conn: psycopg.Connection, kind: str, token: str) -> dict | None:
    """The link's member and payload while it can still be used; None otherwise."""
    return conn.execute("SELECT member, payload FROM links WHERE token_hash = %s AND kind = %s"
                        " AND uses_left > 0 AND expires_at > now()",
                        (_hash(token), kind)).fetchone()


def use(conn: psycopg.Connection, kind: str, token: str) -> dict | None:
    """Use the link once: its member and payload, or None when it is
    unknown, has run out, or has been used up. Two uses at the same moment
    cannot both take the last one."""
    return conn.execute("UPDATE links SET uses_left = uses_left - 1 WHERE token_hash = %s"
                        " AND kind = %s AND uses_left > 0 AND expires_at > now()"
                        " RETURNING member, payload", (_hash(token), kind)).fetchone()
