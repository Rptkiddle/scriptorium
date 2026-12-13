"""Passages: how a publication's text is cut, whatever format it came in.

A reader (tei.py for GROBID's output of a PDF, readers/jats.py for JATS
XML, readers/s2orc.py for Semantic Scholar's records) turns its format into
blocks: a part ("body", "footnote" or "appendix"), the block's sentences
and the heading of the section it stands in. cut() makes the passages from
the blocks, by the same rules for every format.

Size bounds, per part and in reading order: a block under MIN_WORDS words
is joined to the front of the next block of that part (a fragment such as
"where" left around an equation, a heading read as a paragraph); a short
block left at the end of a part joins the passage before it; a block over
MAX_WORDS is cut between sentences into the fewest, roughly equal pieces.
Every word of the blocks ends up in exactly one passage. A single
"sentence" over MAX_WORDS (a table or number column read without sentence
breaks) is cut at word boundaries the same way.

Artefacts: a passage whose share of common function words ("the", "of",
"and", and their German, French, Spanish, Italian and Dutch equivalents)
is below PROSE_MIN is marked `artefact`: a table, a matrix, axis labels,
code or a formula rather than prose. It is stored and shown like any
passage but gets no vector, so passage search never returns it. Prose
scores about 0.35; tables and the like score near 0.

A passage has two texts: `text`, stored and shown, the publication's words
as the reader found them; and `embed_text`, the same without citation and
footnote markers, from which its vector is made (names and years say
nothing about what a paragraph means).

Publishers' download stamps ("Downloaded from ... by ... on <date>",
stamps.py) are cut out of both texts once a passage is formed, and a
passage left empty is dropped; whether a passage is an artefact is judged
on what remains.

A format without sentence marks gives its blocks as marked text: the
block's words with every citation marker wrapped in CITE_OPEN and
CITE_CLOSE. sentences() cuts marked text into sentences and makes the two
texts of each.
"""

import math
import re
from dataclasses import dataclass, field

from scriptorium_server.stamps import strip_stamps

MIN_WORDS = 20
MAX_WORDS = 300
PROSE_MIN = 0.10

FUNCTION_WORDS = frozenset("""
the of and to in a is that for on with as by are be this we it from or at an
which was not their they these have has more can than its our were been
between also such how other but one into there when both may
der die das und ist zu den mit von im nicht ein eine sich auf für dass es
auch wie
le la les et des est un une du que dans pour pas qui sur au par ce
el los las y en que un una por con para es del se lo
il di che non per una sono della gli nel alla anche
de het een en van is dat niet op zijn met voor ook
""".split())  # noqa: SIM905 — one language per line reads better
_STRIP = ".,;:()[]\"'«»“”‘’"

# Private-use characters that no publication's text holds.
CITE_OPEN, CITE_CLOSE = "", ""
# A citation marker, or a run of them with only separators between
# ("[1], [2]", "1–6").
_CITE = re.compile(f"{CITE_OPEN}[^{CITE_CLOSE}]*{CITE_CLOSE}"
                   f"(?:[\\s,;–\\-\\]\\[]*{CITE_OPEN}[^{CITE_CLOSE}]*{CITE_CLOSE})*")
_EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]")
_SPACE_BEFORE = re.compile(r"\s+([.,;:])")
_MARKS = re.compile(f"[{CITE_OPEN}{CITE_CLOSE}]")
# The end of a sentence: closing punctuation, then space, then an opening
# capital, digit, bracket or quote (or a citation marker before one).
_SENTENCE_END = re.compile(
    rf"(?<=[.!?])[\"”’)\]]?{CITE_CLOSE}?\s+(?={CITE_OPEN}?[\"“‘(\[]?[A-Z0-9])")


class EmptyBody(ValueError):
    """The text holds no body (e.g. a scan GROBID could not read, a
    one-page abstract, a record with front matter only)."""


@dataclass
class Passage:
    text: str        # the publication's words, as stored and shown
    embed_text: str  # text without citation and footnote markers
    pages: str       # "3" or "3-5"; "" when the format gives no positions
    part: str        # "body" | "footnote" | "appendix"
    artefact: bool = False  # not prose (PROSE_MIN): stored, not embedded
    section: str = ""       # heading of the section its first words stand in


@dataclass
class Sentence:
    text: str
    embed: str
    pages: set[int] = field(default_factory=set)

    @property
    def words(self) -> int:
        return len(self.text.split())


def clean(s: str) -> str:
    return " ".join(s.split())


def without_citations(marked: str) -> str:
    """Marked text without its citation markers, and without the empty
    brackets and stray spaces they leave behind."""
    text = _EMPTY_BRACKETS.sub(" ", _MARKS.sub("", _CITE.sub(" ", marked)))
    return _SPACE_BEFORE.sub(r"\1", clean(text))


def sentences(marked: str) -> list[Sentence]:
    """Marked text (see the module docstring) as sentences. A cut never
    falls inside a citation marker."""
    out: list[Sentence] = []
    held = ""
    for piece in _SENTENCE_END.split(marked):
        held = f"{held} {piece}" if held else piece
        if held.count(CITE_OPEN) != held.count(CITE_CLOSE):
            continue  # the cut fell inside a marker: keep reading
        stored = clean(_MARKS.sub("", held))
        if stored:
            out.append(Sentence(stored, without_citations(held)))
        held = ""
    if clean(_MARKS.sub("", held)):
        out.append(Sentence(clean(_MARKS.sub("", held)), without_citations(held)))
    return out


def prose_share(text: str) -> float:
    """The share of a text's words that are common function words."""
    words = text.split()
    return sum(w.lower().strip(_STRIP) in FUNCTION_WORDS for w in words) / len(words) if words else 0.0


def _word_pieces(s: Sentence) -> list[Sentence]:
    """A sentence over MAX_WORDS cut at word boundaries into the fewest
    roughly equal pieces; the embed text is cut into as many pieces."""
    if s.words <= MAX_WORDS:
        return [s]
    n = math.ceil(s.words / MAX_WORDS)

    def pieces(text: str) -> list[str]:
        words = text.split()
        size = max(1, math.ceil(len(words) / n))  # an embed text can be empty (all citations)
        return [" ".join(words[i:i + size]) for i in range(0, size * n, size)]

    return [Sentence(t, e, set(s.pages)) for t, e in zip(pieces(s.text), pieces(s.embed), strict=True)]


def _split(ss: list[Sentence]) -> list[list[Sentence]]:
    """Cut a run of sentences into the fewest pieces of at most MAX_WORDS
    words, cutting between sentences and keeping the pieces about equal
    (a sentence over MAX_WORDS is first cut at word boundaries)."""
    ss = [piece for s in ss for piece in _word_pieces(s)]
    total = sum(s.words for s in ss)
    n = math.ceil(total / MAX_WORDS)
    target = total / n
    pieces: list[list[Sentence]] = []
    cur: list[Sentence] = []
    for s in ss:
        size = sum(x.words for x in cur)
        if cur and (size + s.words > MAX_WORDS or (size >= target and len(pieces) < n - 1)):
            pieces.append(cur)
            cur = []
        cur.append(s)
    return [*pieces, cur]


def _passage(ss: list[Sentence], part: str, section: str) -> Passage:
    pages = set().union(*(s.pages for s in ss))
    span = "" if not pages else (str(min(pages)) if min(pages) == max(pages)
                                 else f"{min(pages)}-{max(pages)}")
    text = strip_stamps(" ".join(s.text for s in ss))
    embed = strip_stamps(clean(" ".join(s.embed for s in ss)))
    # nothing left to embed (citations only) counts as not prose
    return Passage(text=text, embed_text=embed, pages=span, part=part,
                   artefact=prose_share(text) < PROSE_MIN or not embed, section=section)


def cut(blocks: list[tuple]) -> list[Passage]:
    """The passages of a publication's blocks, by the rules in this
    module's docstring. A block is (part, sentences) or (part, sentences,
    section heading). Raises EmptyBody when no block is of the body."""
    found = [(b[0], b[1], b[2] if len(b) > 2 else "") for b in blocks if b[1]]
    if not any(part == "body" for part, _, _ in found):
        raise EmptyBody("no body text")
    out: list[Passage] = []
    for part in ("body", "footnote", "appendix"):
        runs: list[tuple[list[Sentence], str]] = []
        pending: list[Sentence] = []
        pending_section = ""
        for p, ss, section in found:
            if p != part:
                continue
            if not pending:
                pending_section = section
            ss = pending + ss
            if sum(s.words for s in ss) < MIN_WORDS:
                pending = ss
                continue
            pending = []
            pieces = _split(ss) if sum(s.words for s in ss) > MAX_WORDS else [ss]
            runs += [(piece, pending_section) for piece in pieces]
        if pending:  # a short block left at the end joins the passage before it
            if runs:
                runs[-1] = (runs[-1][0] + pending, runs[-1][1])
            else:
                runs.append((pending, pending_section))
        out += [p for p in (_passage(r, part, section) for r, section in runs) if p.text]
    return out
