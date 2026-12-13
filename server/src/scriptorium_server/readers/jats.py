"""JATS XML (the journal article format of PubMed Central and of most
publishers) as blocks.

Passages are taken from the same three parts as from a PDF, in this
order: paragraphs of the body, footnotes in the body, paragraphs of the
appendices (<back><app-group>). Everything else stays out: the front
matter with the abstract, figures and tables with their captions and
notes, display formulas, supplementary-material and data or interest
statements, boxed asides, the reference list, acknowledgements and the
other back matter.

A paragraph is a <p> that stands in no other <p>; a list or quotation
inside it is part of it. A citation (<xref ref-type="bibr">) is marked, so
that it is left out of the passage's embed text. Of a formula given in
several forms the MathML is read and the TeX and image forms are not. A
paragraph's section is the title of the nearest <sec> around it.
"""

import re
from xml.etree import ElementTree as ET

from scriptorium_server.passages import (
    CITE_CLOSE,
    CITE_OPEN,
    Passage,
    Sentence,
    clean,
    cut,
    sentences,
)

# Elements whose content is not the running text.
_OUT = frozenset({"fig", "fig-group", "table-wrap", "table-wrap-group", "table-wrap-foot",
                  "caption", "supplementary-material", "disp-formula", "disp-formula-group",
                  "boxed-text", "tex-math", "inline-graphic", "graphic", "media", "fn",
                  "ref-list", "object-id", "label"})
_OUT_SECTIONS = frozenset({"supplementary-material", "data-availability", "coi-statement",
                           "extended-data", "author-contributions", "funding-information",
                           "ethics-statement"})
_NAMESPACE = re.compile(r"^\{[^}]*\}")


def _tag(el: ET.Element) -> str:
    return _NAMESPACE.sub("", el.tag) if isinstance(el.tag, str) else ""


def _marked(el: ET.Element, out: frozenset = _OUT) -> str:
    """An element's text with citations marked and the elements in `out`
    left out (their tail text is kept)."""
    parts = [el.text or ""]
    for child in el:
        tag = _tag(child)
        if tag and tag not in out:
            inner = _marked(child, out)
            if tag == "xref" and child.get("ref-type") == "bibr":
                inner = f"{CITE_OPEN}{inner}{CITE_CLOSE}" if inner.strip() else ""
            elif tag in ("p", "list-item", "title", "break"):
                inner = f" {inner} "
            parts.append(inner)
        parts.append(child.tail or "")
    return "".join(parts)


def _title(sec: ET.Element) -> str:
    title = sec.find("title")
    return clean("".join(title.itertext())) if title is not None else ""


def _paragraphs(root: ET.Element, section: str = "", skip: frozenset = _OUT):
    """(paragraph element, section heading) for every outermost <p> under
    root that stands in none of the `skip` elements."""
    for child in root:
        tag = _tag(child)
        if not tag or tag in skip:
            continue
        if tag == "p":
            yield child, section
        elif tag in ("sec", "app"):
            if (child.get("sec-type") or "").lower() in _OUT_SECTIONS:
                continue
            yield from _paragraphs(child, _title(child) or section, skip)
        else:
            yield from _paragraphs(child, section, skip)


def _block(part: str, el: ET.Element, section: str, out: frozenset = _OUT):
    ss: list[Sentence] = sentences(_marked(el, out))
    return (part, ss, section) if ss else None


def blocks(xml: bytes) -> list[tuple[str, list[Sentence], str]]:
    """(part, sentences, section) for every block of the article."""
    root = ET.fromstring(xml)
    if _tag(root) != "article":
        root = next((el for el in root.iter() if _tag(el) == "article"), root)
    body = root.find("body")
    back = root.find("back")
    found = []
    if body is not None:
        found += [_block("body", p, section) for p, section in _paragraphs(body)]
        # a footnote is read whole, its own <p> elements included
        notes = _OUT - {"fn"}
        table_parts = ("table-wrap", "table-wrap-foot", "fig")
        inside_tables = {id(fn) for wrap in body.iter() if _tag(wrap) in table_parts
                         for fn in wrap.iter("fn")}
        found += [_block("footnote", fn, "", notes) for fn in body.iter("fn")
                  if id(fn) not in inside_tables]
    if back is not None:
        for group in back.iter("app-group"):
            found += [_block("appendix", p, section) for p, section in _paragraphs(group)]
    return [b for b in found if b]


def passages(xml: bytes) -> list[Passage]:
    """The article's passages. Raises EmptyBody when it holds no body."""
    return cut(blocks(xml))
