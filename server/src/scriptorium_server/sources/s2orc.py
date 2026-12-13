"""Semantic Scholar's full-text dataset s2orc_v2, read by its weekly diffs.

Semantic Scholar republishes its datasets as dated releases (about one a
week). A diff between two releases lists update files (records added or
changed, in the dataset's own format, gzipped JSON lines) and delete files
(the corpus IDs of records withdrawn). The list of diffs is one request
with the API key; the files are pre-signed downloads that need no key.

    GET https://api.semanticscholar.org/datasets/v1/release/latest      (no key)
    GET https://api.semanticscholar.org/datasets/v1/diffs/<from>/to/<to>/s2orc_v2

The key allows one request a second over all endpoints, and Semantic
Scholar may suspend a key that exceeds it. It is used for the one diffs
request of a run, asked patiently, and for nothing else here.

The dataset is licensed ODC-BY; Semantic Scholar asks to be credited
(Kinney et al. 2023, "The Semantic Scholar Open Data Platform").
"""

import gzip
import json
import re
from collections.abc import Iterator

import requests

from scriptorium_server.sources import apis, hosts

DATASETS = "https://api.semanticscholar.org/datasets/v1"
_IDS = re.compile(rb'"externalids"\s*:\s*(\{[^{}]*\})')
_ARXIV_VERSION = re.compile(r"v\d+$")


def latest_release(session: requests.Session) -> str:
    """The date of the latest release ("2026-12-08")."""
    return str(apis.request_json(session, "GET", f"{DATASETS}/release/latest")["release_id"])


def diffs(session: requests.Session, start: str, end: str) -> list[dict]:
    """The diffs from release `start` to release `end`, one per pair of
    consecutive releases: {"from_release", "to_release", "update_files",
    "delete_files"}. Needs the key (apis.s2_headers); asked patiently,
    since the key's limit is often reached by others' requests."""
    headers = apis.s2_headers()
    if not headers:
        raise RuntimeError("no Semantic Scholar key: set sources.s2_api_key")
    reply = apis.request_json(session, "GET", f"{DATASETS}/diffs/{start}/to/{end}/s2orc_v2",
                              headers=headers, attempts=6, wait_429=30)
    return list(reply.get("diffs") or [])


def lines(session: requests.Session, url: str) -> Iterator[bytes]:
    """The lines of one gzipped file of a diff, read as it downloads."""
    hosts.before(url)
    with session.get(url, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        yield from gzip.GzipFile(fileobj=resp.raw)


def identifiers(line: bytes) -> tuple[str, str]:
    """A record's (DOI, arXiv ID), lower-cased, the arXiv ID without its
    version; read without parsing the record."""
    found = _IDS.search(line)
    if not found:
        return "", ""
    try:
        ids = json.loads(found.group(1))
    except ValueError:
        return "", ""
    return norm(ids)


def norm(ids: dict) -> tuple[str, str]:
    doi = str(ids.get("DOI") or "").strip().lower()
    arxiv = _ARXIV_VERSION.sub("", str(ids.get("ArXiv") or "").strip().lower())
    return doi, arxiv


def copy_of(record: dict) -> tuple[str, str]:
    """(where the parsed copy came from, the licence the dataset states)."""
    info = record.get("openaccessinfo") or {}
    return str(info.get("url") or ""), str(info.get("license") or "")


def corpus_ids(session: requests.Session, url: str) -> Iterator[int]:
    """The corpus IDs a delete file names."""
    for line in lines(session, url):
        try:
            yield int(json.loads(line)["corpusid"])
        except (ValueError, KeyError, TypeError):
            continue
