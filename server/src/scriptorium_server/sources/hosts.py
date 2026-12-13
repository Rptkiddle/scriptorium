"""Good conduct toward the outside hosts the server asks.

Every request the server sends passes through one gate per host:

- PACE: requests to one host are spaced by that host's interval (PACES;
  DEFAULT_PACE for a host not named), across all threads of the process.
- WAIT WHEN ASKED: a reply that tells the server to wait (429 or 503 with
  a Retry-After header) is obeyed when the wait is at most LONGEST_WAIT
  seconds.
- STOP: a host that keeps refusing, or asks for a longer wait, is left
  alone until a time (Stopped is raised for every further request to it).
  A stop outlasts the job and the process: load() reads the stops from
  the database at the start of a job and save() writes them, with the
  day's request counts per host, at its end.

The counts (requests sent, requests refused with 429) are what an admin
checks against a service's quota.
"""

import datetime
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

import psycopg

DEFAULT_PACE = 0.2   # seconds between requests to one host
PACES = {
    "api.semanticscholar.org": 1.1,          # one request a second for a key
    "api.crossref.org": 0.2,                 # the public pool allows five a second
    "api.openalex.org": 0.1,
    "pmc-oa-opendata.s3.amazonaws.com": 0.05,
    "ftp.ncbi.nlm.nih.gov": 1.0,
    "api.elsevier.com": 0.35,
    "api.springernature.com": 0.5,
}
LONGEST_WAIT = 120.0             # a Retry-After up to this is waited out
STOP_FOR = datetime.timedelta(hours=1)        # the shortest stop


class Stopped(RuntimeError):
    """The host refused the server and is left alone for now."""


_lock = threading.Lock()
_next: dict[str, float] = {}                       # host -> monotonic time of its next request
_stops: dict[str, tuple[datetime.datetime, str]] = {}   # host -> (until, reason)
_sent: Counter = Counter()
_refused: Counter = Counter()


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def before(url: str, sleep=time.sleep) -> None:
    """Call before a request: raises Stopped for a stopped host, else waits
    for the host's turn and counts the request."""
    host = host_of(url)
    with _lock:
        stop = _stops.get(host)
        if stop and stop[0] > _now():
            raise Stopped(f"{host} is left alone until {stop[0]:%Y-%m-%d %H:%M} UTC ({stop[1]})")
        now = time.monotonic()
        at = max(now, _next.get(host, 0.0))
        _next[host] = at + PACES.get(host, DEFAULT_PACE)
        _sent[host] += 1
    if at > now:
        sleep(at - now)


def refused(url: str, retry_after: str | None = None, sleep=time.sleep) -> bool:
    """Call when a reply says to wait (429, or 503 with Retry-After).
    Waits when the host names a wait of at most LONGEST_WAIT seconds and
    returns True; returns False when it names none (the caller waits by
    its own rule); stops the host and raises Stopped when it names a
    longer one."""
    host = host_of(url)
    with _lock:
        _refused[host] += 1
    seconds = _seconds(retry_after)
    if seconds is None:
        return False
    if seconds > LONGEST_WAIT:
        stop(url, f"asked for a wait of {int(seconds)} s", datetime.timedelta(seconds=seconds))
        raise Stopped(f"{host} asked for a wait of {int(seconds)} s")
    sleep(seconds)
    return True


def _seconds(retry_after: str | None) -> float | None:
    """A Retry-After header as seconds: a number, or an HTTP date."""
    if not retry_after:
        return None
    try:
        return max(0.0, float(retry_after))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        return max(0.0, (parsedate_to_datetime(retry_after) - _now()).total_seconds())
    except (TypeError, ValueError):
        return None


def stop(url: str, reason: str, duration: datetime.timedelta = STOP_FOR) -> None:
    """Leave the host of this address alone for `duration`."""
    with _lock:
        _stops[host_of(url)] = (_now() + max(duration, STOP_FOR), reason)


def stops() -> dict[str, tuple[datetime.datetime, str]]:
    """The stops in force."""
    with _lock:
        return {h: s for h, s in _stops.items() if s[0] > _now()}


def load(conn: psycopg.Connection) -> None:
    """Take the stops in force from the database (at the start of a job)."""
    rows = conn.execute("SELECT host, until, reason FROM host_stops WHERE until > now()").fetchall()
    with _lock:
        for r in rows:
            _stops.setdefault(r["host"], (r["until"], r["reason"]))


def save(conn: psycopg.Connection) -> None:
    """Write the stops in force and add the counts since the last save to
    the day's (at the end of a job). Committed here."""
    with _lock:
        current = {h: s for h, s in _stops.items() if s[0] > _now()}
        sent, refusals = dict(_sent), dict(_refused)
        _sent.clear()
        _refused.clear()
    conn.execute("DELETE FROM host_stops WHERE until <= now()")
    for host, (until, reason) in current.items():
        conn.execute("INSERT INTO host_stops (host, until, reason) VALUES (%s, %s, %s)"
                     " ON CONFLICT (host) DO UPDATE SET until = EXCLUDED.until,"
                     " reason = EXCLUDED.reason", (host, until, reason))
    for host in set(sent) | set(refusals):
        conn.execute("INSERT INTO host_usage (host, day, requests, refused)"
                     " VALUES (%s, current_date, %s, %s) ON CONFLICT (host, day) DO UPDATE SET"
                     " requests = host_usage.requests + EXCLUDED.requests,"
                     " refused = host_usage.refused + EXCLUDED.refused",
                     (host, sent.get(host, 0), refusals.get(host, 0)))
    conn.commit()


def reset() -> None:
    """Forget everything held in memory (the tests)."""
    with _lock:
        _next.clear()
        _stops.clear()
        _sent.clear()
        _refused.clear()
