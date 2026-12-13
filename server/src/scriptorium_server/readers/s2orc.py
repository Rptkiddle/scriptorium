"""Semantic Scholar's full-text records (dataset s2orc_v2) as blocks.

A record holds the body as one string (`body.text`) and, in
`body.annotations`, JSON lists of character spans into it: `paragraph`,
`sentence`, `section_header` and `bib_ref` (citation markers). Semantic
Scholar made the text from a PDF with GROBID; the reference list is held
apart (`bibliography`) and is not read here.

Every paragraph is a block of the body: the record does not tell
footnotes or appendices from the body, and gives no page positions. A
paragraph's section is the last heading before it; a heading that is a
figure or table label is not a section.
"""

import json
import re

from scriptorium_server.passages import (
    CITE_CLOSE,
    CITE_OPEN,
    Passage,
    Sentence,
    clean,
    cut,
    sentences,
    without_citations,
)

_LABEL = re.compile(r"(?i)^(fig(ure)?|table|tab|algorithm|scheme|chart)\b\.?\s*\d*")


def _spans(annotations: dict, kind: str) -> list[tuple[int, int]]:
    """The (start, end) spans of one kind, in reading order."""
    raw = annotations.get(kind)
    found = json.loads(raw) if isinstance(raw, str) else (raw or [])
    return sorted((int(s["start"]), int(s["end"])) for s in found)


def _mark(text: str, start: int, end: int, cites: list[tuple[int, int]]) -> str:
    """text[start:end] with the citation markers inside it marked."""
    marked, at = [], start
    for a, b in cites:
        if a >= at and b <= end:
            marked += [text[at:a], CITE_OPEN, text[a:b], CITE_CLOSE]
            at = b
    marked.append(text[at:end])
    return "".join(marked)


def _sentence(text: str, start: int, end: int, cites: list[tuple[int, int]]) -> Sentence | None:
    """The sentence text[start:end], with the citation markers inside it
    left out of its embed text."""
    stored = clean(text[start:end])
    if not stored:
        return None
    return Sentence(stored, without_citations(_mark(text, start, end, cites)))


def blocks(record: dict) -> list[tuple[str, list[Sentence], str]]:
    """(part, sentences, section) for every paragraph of the record."""
    body = record.get("body") or {}
    text = body.get("text") or ""
    annotations = body.get("annotations") or {}
    cites = _spans(annotations, "bib_ref")
    marks = _spans(annotations, "sentence")
    headers = [(a, clean(text[a:b])) for a, b in _spans(annotations, "section_header")]
    headers = [(a, h) for a, h in headers if h and not _LABEL.match(h)]
    found = []
    si = ci = hi = 0
    section = ""
    for start, end in _spans(annotations, "paragraph"):
        while hi < len(headers) and headers[hi][0] < start:
            section = headers[hi][1]
            hi += 1
        while si < len(marks) and marks[si][1] <= start:
            si += 1
        while ci < len(cites) and cites[ci][1] <= start:
            ci += 1
        inside = []
        j = si
        while j < len(marks) and marks[j][0] < end:
            inside.append(marks[j])
            j += 1
        k = ci
        here = []
        while k < len(cites) and cites[k][0] < end:
            here.append(cites[k])
            k += 1
        if inside:
            # text of the paragraph that no sentence span covers stays in:
            # each sentence runs to the start of the next
            bounds = [start] + [a for a, _ in inside[1:]] + [end]
            ss = [_sentence(text, bounds[i], bounds[i + 1], here) for i in range(len(inside))]
        else:
            ss = sentences(_mark(text, start, end, here))
        ss = [s for s in ss if s]
        if ss:
            found.append(("body", ss, section))
    return found


def passages(record: dict) -> list[Passage]:
    """The record's passages. Raises EmptyBody when it holds no body."""
    return cut(blocks(record))
