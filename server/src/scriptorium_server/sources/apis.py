"""Requests to the outside sources: Crossref, Semantic Scholar, OpenAlex.

One retrying JSON request with per-caller retry settings, the Crossref
wrapper, the Semantic Scholar key header, and a text normaliser. Requests
that carry an API key never follow redirects, so a key reaches only the
host it was meant for. Every request passes the host's gate (hosts.py):
it is paced, a wait the host asks for is obeyed, and a host that keeps
refusing is left alone.
"""

import os
import re
import time

import requests

from scriptorium_server.identity import (
    norm_doi,  # noqa: F401 (used by callers of this module)
)
from scriptorium_server.sources import hosts

CROSSREF = "https://api.crossref.org"
S2 = "https://api.semanticscholar.org/graph/v1"
OPENALEX = "https://api.openalex.org"
KEY_HEADERS = {"x-api-key", "x-els-apikey", "x-els-insttoken"}


# Set once at start-up from the server's settings (configure()); empty
# until then, so nothing is sent that was not set.
_configured = {"contact_email": "", "s2_api_key": ""}


def configure(contact_email: str = "", s2_api_key: str = "") -> None:
    """Give this module the contact address and Semantic Scholar key from
    the server's settings."""
    _configured.update(contact_email=contact_email.strip(), s2_api_key=s2_api_key.strip())


def contact_email() -> str:
    """The contact address for the APIs' polite pools; empty when not set."""
    return _configured["contact_email"]


def mailto() -> dict:
    """The mailto request parameter, or nothing when no address is set."""
    email = contact_email()
    return {"mailto": email} if email else {}


def http_session(agent: str) -> requests.Session:
    """A session identifying the calling job (Crossref's polite pool)."""
    s = requests.Session()
    email = contact_email()
    s.headers["User-Agent"] = f"scriptorium-{agent}" + (f" (mailto:{email})" if email else "")
    return s


def s2_headers() -> dict:
    """The Semantic Scholar key header: S2_API_KEY from the environment,
    else the server's settings; empty when neither is set. Send it to
    api.semanticscholar.org only, and never with redirects followed."""
    key = os.environ.get("S2_API_KEY", "") or _configured["s2_api_key"]
    return {"x-api-key": key} if key else {}


def request_json(
    session: requests.Session, method: str, url: str, *,
    params: dict | None = None, json_body: dict | None = None,
    headers: dict | None = None, attempts: int = 4, wait_429: float = 5, wait_error: float = 2,
    not_found: dict | None = None, timeout: float = 45,
) -> dict:
    """GET or POST url and return the JSON body, retrying rate limits
    (429: wait_429 × attempt seconds) and request errors: timeouts (408),
    server errors, network errors and unreadable bodies (wait_error ×
    attempt seconds, re-raised on the last attempt). Other client errors
    (4xx) raise at once, since asking again cannot change the answer; a
    404 returns not_found instead when it is given. Semantic Scholar calls
    carry the key header. A call carrying a key (a key header, or an
    api_key parameter) does not follow redirects, so the key never reaches
    another host. A reply that names a wait (Retry-After) is obeyed in
    place of wait_429; a host still refusing at the last attempt is left
    alone for a time (hosts.Stopped, a RuntimeError, also for every later
    request to it)."""
    headers = {**(s2_headers() if url.startswith(S2) else {}), **(headers or {})}
    keyed = (any(h.lower() in KEY_HEADERS for h in headers)
             or "api_key" in (params or {}))
    for attempt in range(attempts):
        try:
            hosts.before(url)
            resp = session.request(method, url, params=params, json=json_body,
                                   headers=headers, timeout=timeout,
                                   allow_redirects=not keyed)
            asked = (getattr(resp, "headers", None) or {}).get("Retry-After")
            if resp.status_code == 429 or (resp.status_code == 503 and asked):
                if not hosts.refused(url, asked):
                    time.sleep(wait_429 * (attempt + 1))
                continue
            if resp.status_code == 404 and not_found is not None:
                return not_found
            if 400 <= resp.status_code < 500 and resp.status_code != 408:
                break
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if attempt == attempts - 1:
                raise
            time.sleep(wait_error * (attempt + 1))
    else:
        hosts.stop(url, f"refused {attempts} requests in a row")
        raise hosts.Stopped(f"rate-limited after {attempts} attempts: {url}")
    # A client error ended the loop.
    raise requests.HTTPError(f"{resp.status_code} Client Error for url: {url}", response=resp)


def request_bytes(session: requests.Session, url: str, *, headers: dict | None = None,
                  attempts: int = 4, wait_429: float = 5, wait_error: float = 2,
                  timeout: float = 60) -> bytes | None:
    """GET url and return the body, or None for a 404. Retried and gated
    like request_json; never used with a key."""
    for attempt in range(attempts):
        try:
            hosts.before(url)
            resp = session.get(url, headers=headers, timeout=timeout)
            asked = (getattr(resp, "headers", None) or {}).get("Retry-After")
            if resp.status_code == 429 or (resp.status_code == 503 and asked):
                if not hosts.refused(url, asked):
                    time.sleep(wait_429 * (attempt + 1))
                continue
            if resp.status_code == 404:
                return None
            if 400 <= resp.status_code < 500 and resp.status_code != 408:
                raise requests.HTTPError(f"{resp.status_code} Client Error for url: {url}",
                                         response=resp)
            resp.raise_for_status()
            return resp.content
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", 500)
            if attempt == attempts - 1 or (400 <= status < 500 and status != 408):
                raise
            time.sleep(wait_error * (attempt + 1))
        except requests.RequestException:
            if attempt == attempts - 1:
                raise
            time.sleep(wait_error * (attempt + 1))
    hosts.stop(url, f"refused {attempts} requests in a row")
    raise hosts.Stopped(f"rate-limited after {attempts} attempts: {url}")


def crossref_get(session: requests.Session, url: str, **params) -> dict:
    """A Crossref API call (polite pool), returning the response's message."""
    params.update(mailto())
    return request_json(session, "GET", url, params=params)["message"]


def strip_jats(text: str) -> str:
    """Plain text from Crossref's JATS-tagged abstracts."""
    return " ".join(re.sub(r"<[^>]+>", " ", text or "").split())
