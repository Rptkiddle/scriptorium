"""Members.

A member is a person the login provider (login.py) has logged in. The
server knows a member by the provider's address and the provider's
identifier for the person, and stores nothing else about them: it makes the
row at the first login, and names the member by that identifier. Signing
in to the web page (web.py) goes through the same provider and finds or
makes the same row.

Revoking a member keeps the row, and with it what the member uploaded,
their collections and the usage log, and refuses their login from then on.

An admin is a member who may use the admin menu. The mark is set and
removed on the host only, so a stolen login cannot make more admins.

Rows made before logins were the only way in carry a name; such a member
is shown by that name.
"""

import psycopg


# -- members who log in ---------------------------------------------------------


def by_login(conn: psycopg.Connection, issuer: str, subject: str) -> dict | None:
    """The member row of a login, revoked or not; None when the person has
    not logged in before."""
    return conn.execute(f"SELECT id, {SHOWN} AS name, admin, subject, revoked_at FROM members"
                        " WHERE issuer = %s AND subject = %s", (issuer, subject)).fetchone()


def create_login(conn: psycopg.Connection, issuer: str, subject: str) -> dict:
    """The new member row of a first login: a number and the login, nothing else."""
    conn.execute("INSERT INTO members (issuer, subject) VALUES (%s, %s)"
                 " ON CONFLICT DO NOTHING", (issuer, subject))
    return by_login(conn, issuer, subject)


def for_login(conn: psycopg.Connection, issuer: str, subject: str) -> dict:
    """The member row of a login, made at the first login; revoked or not."""
    return by_login(conn, issuer, subject) or create_login(conn, issuer, subject)


# -- naming a member ------------------------------------------------------------

SHOWN = "coalesce(name, subject)"  # how a member is shown: an old row's name, else the login's identifier


def find(conn: psycopg.Connection, who: str) -> dict | None:
    """The member a name refers to: the login's identifier, or the name of
    a row made before logins were the only way in."""
    return conn.execute(f"SELECT id, {SHOWN} AS name, admin, revoked_at FROM members"
                        " WHERE name = %(who)s OR (name IS NULL AND subject = %(who)s)",
                        {"who": who.strip()}).fetchone()


def revoke(conn: psycopg.Connection, who: str) -> bool:
    """Refuse the member's login from now on; False when there is no such
    active member."""
    found = find(conn, who)
    if found is None or found["revoked_at"]:
        return False
    conn.execute("UPDATE members SET revoked_at = now() WHERE id = %s", (found["id"],))
    return True


def listing(conn: psycopg.Connection) -> list[dict]:
    """Every member, oldest first: id, name (the login's identifier for a
    member without one), whether they log in, admin, created_at, revoked_at."""
    return conn.execute(f"SELECT id, {SHOWN} AS name, subject IS NOT NULL AS login, admin,"
                        " created_at, revoked_at FROM members ORDER BY id").fetchall()


def set_admin(conn: psycopg.Connection, who: str, admin: bool = True) -> bool:
    """Make an active member an admin, or an admin a plain member again;
    False when there is no such active member."""
    found = find(conn, who)
    if found is None or found["revoked_at"]:
        return False
    conn.execute("UPDATE members SET admin = %s WHERE id = %s", (admin, found["id"]))
    return True


def activity(conn: psycopg.Connection) -> list[dict]:
    """Every member with what the usage log and the upload jobs hold about
    them, oldest first: requests in all and in the last seven days, the
    last request, PDFs uploaded and how many of those were stored."""
    return conn.execute(
        "SELECT m.id, coalesce(m.name, m.subject) AS name,"
        " m.subject IS NOT NULL AS login, m.admin, m.created_at, m.revoked_at,"
        " coalesce(u.requests, 0) AS requests, coalesce(u.requests_7_days, 0) AS requests_7_days,"
        " u.last_request, coalesce(j.uploads, 0) AS pdf_uploads,"
        " coalesce(j.stored, 0) AS pdf_uploads_stored"
        " FROM members m"
        " LEFT JOIN (SELECT member, count(*) AS requests, max(at) AS last_request,"
        "   count(*) FILTER (WHERE at > now() - interval '7 days') AS requests_7_days"
        "   FROM usage_log WHERE member IS NOT NULL GROUP BY member) u ON u.member = m.id"
        " LEFT JOIN (SELECT member, count(*) AS uploads,"
        "   count(*) FILTER (WHERE status = 'done' AND summary LIKE 'stored:%') AS stored"
        "   FROM jobs WHERE kind = 'extraction' AND member IS NOT NULL GROUP BY member) j"
        "   ON j.member = m.id ORDER BY m.id").fetchall()
