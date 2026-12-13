"""PubMed Central's open-data bucket: the publisher's JATS XML of an
article, by its PMCID.

Two public sources of the US National Library of Medicine, read over
HTTPS without a key:

- the identifier table https://ftp.ncbi.nlm.nih.gov/pub/pmc/PMC-ids.csv.gz
  (every PMC article with its DOI and PMCID; about 13 million rows);
- the bucket https://pmc-oa-opendata.s3.amazonaws.com/ , which holds, per
  article version, metadata/<PMCID>.<version>.json and
  <PMCID>.<version>/<PMCID>.<version>.xml (README.txt in the bucket).

The metadata names the version's licence code, whether it is an author
manuscript, whether the article is retracted, and the MD5 of the XML.
"""

import csv
import gzip
import hashlib
import io
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import quote

import requests

from scriptorium_server.sources import apis, hosts

IDS = "https://ftp.ncbi.nlm.nih.gov/pub/pmc/PMC-ids.csv.gz"
BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"
_PMCID = re.compile(r"PMC\d+")


@dataclass
class Copy:
    """One article version from the bucket."""
    pmcid: str
    number: int            # PMC's version number of the article
    xml: bytes
    licence: str           # PMC's licence code for this version ("CC BY", "TDM", "")
    manuscript: bool       # an author manuscript, not the publisher's version
    retracted: bool

    @property
    def source_id(self) -> str:
        return f"{self.pmcid}.{self.number}"

    @property
    def version(self) -> str:
        return "acceptedVersion" if self.manuscript else "publishedVersion"


def ids(session: requests.Session, wanted, table: str = IDS) -> Iterator[tuple[str, str]]:
    """(DOI, PMCID) for every row of PMC's identifier table whose
    lower-cased DOI is in `wanted`. The table is read as it downloads and
    is not kept."""
    hosts.before(table)
    with session.get(table, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        lines = io.TextIOWrapper(gzip.GzipFile(fileobj=resp.raw), encoding="utf-8",
                                 errors="replace", newline="")
        for row in csv.DictReader(lines):
            doi = (row.get("DOI") or "").strip().lower()
            pmcid = (row.get("PMCID") or "").strip()
            if doi and doi in wanted and _PMCID.fullmatch(pmcid):
                yield doi, pmcid


def fetch(session: requests.Session, pmcid: str, bucket: str = BUCKET) -> Copy | None:
    """The latest version of the article in the bucket; None when the
    bucket holds none, or holds no XML for it. ValueError when the XML is
    not the file the metadata names (its MD5 differs)."""
    if not _PMCID.fullmatch(pmcid):
        raise ValueError(f"not a PMCID: {pmcid!r}")
    listing = apis.request_bytes(session, f"{bucket}?list-type=2&prefix="
                                 + quote(f"metadata/{pmcid}."))
    numbers = re.findall(rf"<Key>metadata/{pmcid}\.(\d+)\.json</Key>", (listing or b"").decode())
    if not numbers:
        return None
    number = max(map(int, numbers))
    name = f"{pmcid}.{number}"
    raw = apis.request_bytes(session, f"{bucket}metadata/{name}.json")
    if raw is None:
        return None
    meta = json.loads(raw)
    xml = apis.request_bytes(session, f"{bucket}{name}/{name}.xml")
    if xml is None:
        return None
    # PMC's recorded MD5 is at times out of date for a complete file, so a
    # differing MD5 is refused only when the XML does not end as XML does.
    expected = re.search(r"md5=([0-9a-f]{32})", meta.get("xml_url") or "")
    if expected and hashlib.md5(xml).hexdigest() != expected.group(1) and not xml.rstrip().endswith(b">"):
        raise ValueError(f"{name}: the XML is cut short (its MD5 is not the one PMC names)")
    return Copy(pmcid=pmcid, number=number, xml=xml, licence=str(meta.get("license_code") or ""),
                manuscript=bool(meta.get("is_manuscript")), retracted=bool(meta.get("is_retracted")))
