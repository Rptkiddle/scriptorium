"""GROBID's TEI output: turning it into passages, and keeping it on disk.

GROBID parses a PDF into TEI XML: the body as headed sections of paragraphs
(<p>, each split into sentences <s>), footnotes as <note place="foot">, and
the back matter (references, acknowledgements, funding, appendices) in
<back>. Each sentence carries its position on the page (coords), so every
passage knows its pages.

Passages are taken from three parts of the paper, in this order: body
paragraphs, footnotes, appendix paragraphs. Everything else stays out:
the abstract (item search covers it), figure and table captions and
contents, formulas, references, acknowledgements, funding and data
statements. Excluded text is not lost: the paper's whole TEI is kept
(TeiStore), so passages can be cut again later without GROBID.

How the blocks become passages (size bounds, artefacts, the two texts of
a passage, download stamps) is the same for every format: passages.py.
"""

import gzip
import json
import os
import re
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from scriptorium_server.passages import (  # noqa: F401 — names other modules take from here
    MAX_WORDS,
    MIN_WORDS,
    PROSE_MIN,
    EmptyBody,
    Passage,
    cut,
    prose_share,
)
from scriptorium_server.passages import Sentence as _Sentence
from scriptorium_server.passages import clean as _clean

T = "{http://www.tei-c.org/ns/1.0}"

# GROBID's request for every PDF: page positions on paragraphs and
# sentences, sentence marks, no outside lookups (consolidation off). This
# exact string is recorded beside each stored TEI; a stored TEI made with
# other settings is not used. Changing the settings means changing this
# string AND raising fulltext.PARSER_VERSION, so every paper is parsed again.
GROBID_FORM = (("consolidateHeader", "0"), ("consolidateCitations", "0"),
               ("consolidateFunders", "0"), ("segmentSentences", "1"),
               ("teiCoordinates", "p"), ("teiCoordinates", "s"))
GROBID_REQUEST = "processFulltextDocument;" + ";".join(f"{k}={v}" for k, v in GROBID_FORM)

# GROBID sometimes writes its own placeholder ("foot_0") where a footnote
# marker should be; it is not the paper's text.
_FOOT_PLACEHOLDER = re.compile(r"foot_\d+")


def _pages(el: ET.Element) -> set[int]:
    """The pages an element's coords cover ("page,x,y,w,h;page,...")."""
    return {int(box.split(",", 1)[0]) for box in el.get("coords", "").split(";")
            if box and box.split(",", 1)[0].isdigit()}


def _texts(el: ET.Element) -> tuple[str, str]:
    """An element's (stored, embed) text. Stored keeps everything but
    GROBID's footnote placeholders; embed also drops citation (bibr) and
    footnote markers. A dropped element's tail text is kept."""
    stored, embed = [el.text or ""], [el.text or ""]
    for child in el:
        is_ref = child.tag == f"{T}ref"
        kind = child.get("type") if is_ref else None
        inner_stored, inner_embed = _texts(child)
        if not (kind == "foot" and _FOOT_PLACEHOLDER.fullmatch(inner_stored.strip())):
            stored.append(inner_stored)
        if kind not in ("bibr", "foot"):
            embed.append(inner_embed)
        stored.append(child.tail or "")
        embed.append(child.tail or "")
    return "".join(stored), "".join(embed)


def _sentences(block: ET.Element) -> list[_Sentence]:
    """A block's sentences, each with its pages. Text outside any <s>
    (rare) becomes a sentence of its own with the block's pages."""
    found = list(block.iter(f"{T}s"))
    if not found:
        stored, embed = _texts(block)
        return [_Sentence(_clean(stored), _clean(embed), _pages(block))] if _clean(stored) else []
    out = []
    for s in found:
        stored, embed = _texts(s)
        if _clean(stored):
            out.append(_Sentence(_clean(stored), _clean(embed), _pages(s) or _pages(block)))
    return out


def _outside(root: ET.Element, *tags: str) -> Iterator[ET.Element]:
    """The <p> elements under root that are not inside any of `tags`."""
    def walk(el: ET.Element) -> Iterator[ET.Element]:
        for child in el:
            if child.tag in tags:
                continue
            if child.tag == f"{T}p":
                yield child
            else:
                yield from walk(child)
    yield from walk(root)


def blocks(tei: ET.Element) -> list[tuple[str, list[_Sentence]]]:
    """(part, sentences) for every block the passages are made from, in
    reading order: body paragraphs, footnotes, appendix paragraphs."""
    text = tei.find(f"{T}text")
    body = text.find(f"{T}body") if text is not None else None
    back = text.find(f"{T}back") if text is not None else None
    found: list[tuple[str, list[_Sentence]]] = []
    if body is not None:
        found += [("body", _sentences(p)) for p in _outside(body, f"{T}figure", f"{T}note")]
    if text is not None:
        found += [("footnote", _sentences(n)) for n in text.iter(f"{T}note")
                  if n.get("place") == "foot"]
    if back is not None:
        for div in back.findall(f"{T}div"):
            if div.get("type") == "annex":
                found += [("appendix", _sentences(p))
                          for p in _outside(div, f"{T}figure", f"{T}note")]
    return [(part, ss) for part, ss in found if ss]


def passages(tei_xml: bytes) -> list[Passage]:
    """The paper's passages (passages.cut over this TEI's blocks). Raises
    EmptyBody when the TEI holds no body text."""
    return cut(blocks(ET.fromstring(tei_xml)))


class TeiStore:
    """Each paper's GROBID output, gzipped, as <dir>/<item key>.tei.xml.gz,
    with a record of every GROBID attempt in <dir>/parsed.jsonl (item key,
    source PDF, the PDF's md5, GROBID version, request settings, HTTP
    status, seconds, time). A stored TEI is used only when the latest
    record for its paper shows success with the current settings and the
    md5 of the PDF now attached."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.record = directory / "parsed.jsonl"
        self._latest: dict[str, dict] | None = None
        self._lock = threading.Lock()  # a sync's GROBID workers write at once

    def path(self, key: str) -> Path:
        return self.dir / f"{key}.tei.xml.gz"

    def latest(self) -> dict[str, dict]:
        if self._latest is None:
            self._latest = {}
            if self.record.exists():
                for line in self.record.read_text().splitlines():
                    if line.strip():
                        row = json.loads(line)
                        self._latest[row["key"]] = row
        return self._latest

    def usable(self, key: str, md5: str) -> bool:
        row = self.latest().get(key)
        return bool(row and row.get("http") == 200 and row.get("md5") == md5
                    and row.get("settings") == GROBID_REQUEST and self.path(key).exists())

    def read(self, key: str) -> bytes:
        return gzip.decompress(self.path(key).read_bytes())

    def _append(self, row: dict) -> None:
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.record, "a") as f:
                f.write(json.dumps(row) + "\n")
            self.latest()[row["key"]] = row

    def put(self, key: str, pdf: str, md5: str, grobid: str, http: int, secs: float,
            tei: bytes | None = None, error: str = "") -> None:
        """Record one GROBID attempt; on success, store its TEI first (to a
        temporary name, then renamed, so a stopped run leaves no half file)."""
        if tei is not None:
            self.dir.mkdir(parents=True, exist_ok=True)
            part = self.path(key).with_name(self.path(key).name + ".part")
            part.write_bytes(gzip.compress(tei))
            os.replace(part, self.path(key))
        row = {"key": key, "pdf": pdf, "md5": md5, "grobid": grobid,
               "settings": GROBID_REQUEST, "http": http, "secs": round(secs, 2),
               "at": datetime.now(UTC).isoformat(timespec="seconds")}
        if error:
            row["error"] = error[:300]
        self._append(row)

    def remove(self, key: str) -> None:
        """Delete a paper's stored TEI (its attachment is gone). The record
        keeps its history."""
        self.path(key).unlink(missing_ok=True)
