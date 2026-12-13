"""Authentication, the rate limit and the usage log, in one place: every
request of a member passes through handle().

handle() finds the member for the login token or the web page's session
(identify() below; 401 otherwise), applies the rate per member (429),
refuses a member who has not accepted the notice (428, notice.py), runs the
request, and writes one usage_log row whatever the outcome: member,
request name, all inputs, the full reply or the error, status, duration,
the route and the agent the request came through, and the server's code
version. No network address is read or stored. A request that names no
member (no login, or one that is not accepted) is refused and leaves no row,
so that someone without a login cannot fill the log.
"""

import os
import time
from collections.abc import Callable
from contextlib import AbstractContextManager

import psycopg
from fastapi import Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from scriptorium_server import login as member_login
from scriptorium_server import members, notice, web
from scriptorium_server.retrieval import BadRequest

ROUTE_HEADER = "x-scriptorium-route"    # the route a request came through, set inside the server
AGENT_HEADER = "x-scriptorium-agent"    # the name of the agent app that sent it

Connect = Callable[[], AbstractContextManager[psycopg.Connection]]


class Refused(Exception):
    """A request the server will not serve: an HTTP status and a plain message."""

    def __init__(self, status: int, message: str):
        self.status, self.message = status, message
        super().__init__(message)


def check_limit(count: int | None, per_request: int, what: str = "results") -> None:
    """Refuse a request for more than the per-request maximum."""
    if count is not None and count > per_request:
        raise Refused(400, f"this request asks for {count} {what}; the most one request may ask"
                           f" for is {per_request} (the server's limit per request)")


def require_admin(member: dict) -> None:
    """Refuse a member who is not an admin."""
    if not member.get("admin"):
        raise Refused(403, "this request is for the server's admins")


def _bearer(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def identify(conn: psycopg.Connection, request: Request, login: member_login.Login) -> dict:
    """The member a request comes from; Refused otherwise.

    The request carries the login provider's access token. A token of a
    person not seen before makes a new member. A request without a token,
    from the web page (the header web.WEB_HEADER), is identified by the
    page's session cookie instead (web.py)."""
    bearer = _bearer(request)
    if not bearer and request.headers.get(web.WEB_HEADER) == "1":
        member = web.session_member(conn, request.cookies.get(web.SESSION_COOKIE, ""))
        if member is None:
            raise Refused(401, "not signed in, or the session has ended: sign in again")
        return member
    if not login.issuer:
        raise Refused(503, "this server has no login provider set up yet (the setting"
                           " login.issuer), so it cannot tell who is asking")
    if not bearer:
        raise Refused(401, "not logged in: this request carries no login token")
    try:
        claims = login.claims(bearer)
    except member_login.Invalid as exc:
        raise Refused(401, f"login not accepted: {exc}") from exc
    member = members.for_login(conn, login.issuer, claims["sub"])
    if member["revoked_at"]:
        raise Refused(403, "this user's access has been revoked by the server's administrators")
    return {**member, "client": claims.get("azp")}


def handle(connect: Connect, request: Request, name: str, inputs: dict,
           run: Callable[[psycopg.Connection, dict], dict], per_minute: int,
           login: member_login.Login, notice_free: bool = False, member: dict | None = None):
    """Serve one request of a member and log it. `run(conn, member)` does
    the work and returns the reply as a dict (or a ready response, whose
    `logged` attribute is what the log keeps). `notice_free` marks the few
    requests a member may make before accepting the notice: those by which
    they read and accept it. `member` is given by a request that came by
    one of the member's links (links.py) instead of with their login."""
    started = time.monotonic()
    member_id, status, logged = None, 200, None
    route, agent = request.headers.get(ROUTE_HEADER), request.headers.get(AGENT_HEADER)
    with connect() as conn:
        try:
            member = member or identify(conn, request, login)
            member_id = member["id"]
            conn.commit()  # a member made by this request stays, whatever follows
            recent = conn.execute(
                "SELECT count(*) AS n FROM usage_log WHERE member = %s"
                " AND at > now() - interval '1 minute'", (member_id,)).fetchone()["n"]
            if recent >= per_minute:
                raise Refused(429, f"rate limit: a user may send at most {per_minute} requests"
                                   " a minute (the server's rate per member); wait and try again")
            if not notice_free and not notice.accepted(conn, member_id):
                raise Refused(428, notice.REQUIRED)
            reply = run(conn, member)
            conn.commit()
            logged = getattr(reply, "logged", reply)
            return reply
        except (Refused, BadRequest) as exc:
            conn.rollback()
            status = exc.status if isinstance(exc, Refused) else 400
            logged = {"error": str(exc)}
            return JSONResponse(logged, status_code=status)
        except Exception as exc:
            conn.rollback()
            status, logged = 500, {"error": f"{type(exc).__name__}: {exc}"}
            raise
        finally:
            if member_id is not None:
                conn.execute(
                    "INSERT INTO usage_log (member, request, inputs, reply, status, duration_ms,"
                    " client_version, agent, server_commit)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (member_id, name, Jsonb(inputs), Jsonb(logged), status,
                     int((time.monotonic() - started) * 1000), route, agent,
                     os.environ.get("SCRIPTORIUM_COMMIT") or None))
                conn.commit()
