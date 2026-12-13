"""The readers of formats other than GROBID's TEI (readers/jats.py,
readers/s2orc.py) and the marked-text helpers they share (passages.py)."""

import json

import pytest

from scriptorium_server import passages as P
from scriptorium_server.readers import jats, s2orc

O, C = P.CITE_OPEN, P.CITE_CLOSE
PROSE = ("The members of the panel were asked about their use of the news and of the "
         "platforms on which they read it, and the answers were compared with the logs. ")


def test_sentences_cut_marked_text_and_drop_citations_from_the_embed_text():
    found = P.sentences(f"Shown before ({O}Smith 2020{C}; {O}Lee 2021{C}). Ranges too{O}1{C}–{O}6{C}. "
                        f"Next [{O}3{C}], [{O}4{C}] works.")
    assert [s.text for s in found] == ["Shown before (Smith 2020; Lee 2021).", "Ranges too1–6.",
                                       "Next [3], [4] works."]
    assert [s.embed for s in found] == ["Shown before.", "Ranges too.", "Next works."]


def test_a_sentence_is_never_cut_inside_a_citation():
    found = P.sentences(f"As argued ({O}Smith et al. 2020{C}) before. Then more.")
    assert [s.text for s in found] == ["As argued (Smith et al. 2020) before.", "Then more."]


def test_a_passage_carries_the_section_of_its_first_block():
    blocks = [("body", [P.Sentence("Short one.", "Short one.")], "Introduction"),
              ("body", [P.Sentence(PROSE, PROSE)], "Method"),
              ("body", [P.Sentence(PROSE, PROSE)], "Method")]
    found = P.cut(blocks)
    assert [p.section for p in found] == ["Introduction", "Method"]
    assert found[0].text.startswith("Short one.")


JATS = f"""<article><front><article-meta><abstract><p>{PROSE}</p></abstract></article-meta></front>
<body>
 <sec sec-type="intro"><title>1. Introduction</title>
  <p>{PROSE}<xref ref-type="bibr" rid="r1">1</xref>–<xref ref-type="bibr" rid="r2">3</xref>
     See <xref ref-type="fig" rid="f1">Fig. 1</xref>.<fn><p>{PROSE} A note.</p></fn></p>
  <fig id="f1"><caption><p>{PROSE} A caption.</p></caption></fig>
  <table-wrap><table><tr><td><p>{PROSE}</p></td></tr></table>
   <table-wrap-foot><fn><p>{PROSE} A table note.</p></fn></table-wrap-foot></table-wrap>
  <p>{PROSE}<list><list-item><p>An item of a list in the paragraph.</p></list-item></list>
     <inline-formula><alternatives><tex-math>\\alpha</tex-math>
     <mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mi>α</mml:mi></mml:math>
     </alternatives></inline-formula></p>
 </sec>
 <sec sec-type="supplementary-material"><title>Supplement</title><p>{PROSE} Supplement.</p></sec>
</body>
<back><ack><p>{PROSE} Thanks.</p></ack>
 <app-group><app><title>Appendix A</title><p>{PROSE} Appended.</p></app></app-group>
 <ref-list><ref><mixed-citation>{PROSE}</mixed-citation></ref></ref-list></back></article>"""


def test_jats_takes_body_footnotes_and_appendix_and_nothing_else():
    found = jats.passages(JATS.encode())
    assert [(p.part, p.section) for p in found] == [
        ("body", "1. Introduction"), ("body", "1. Introduction"),
        ("footnote", ""), ("appendix", "Appendix A")]
    text = " ".join(p.text for p in found)
    for left_out in ("A caption", "A table note", "Supplement.", "Thanks.", "\\alpha"):
        assert left_out not in text
    assert "An item of a list in the paragraph." in found[1].text and "α" in found[1].text
    assert "A note." in found[2].text and "A note." not in found[0].text
    assert "1–3" in found[0].text and "1–3" not in found[0].embed_text
    assert "Fig. 1" in found[0].embed_text


def test_jats_without_a_body_is_refused():
    with pytest.raises(P.EmptyBody):
        jats.passages(b"<article><front/><back/></article>")


def _record(text, **spans):
    return {"corpusid": 1, "body": {"text": text, "annotations": {
        kind: json.dumps([{"start": a, "end": b} for a, b in found]) for kind, found in spans.items()}}}


def test_s2orc_reads_paragraphs_with_their_sections_and_without_citations():
    first, second = PROSE + "As shown [1].", PROSE + "Second paragraph."
    text = f"Table 2\n\n{first}\n\n2 Method\n\n{second}"
    a = text.index(first)
    b = text.index(second)
    cite = text.index("[1]")
    record = _record(text, paragraph=[(a, a + len(first)), (b, b + len(second))],
                     sentence=[(a, a + len(PROSE)), (a + len(PROSE), a + len(first))],
                     section_header=[(0, 7), (text.index("2 Method"), text.index("2 Method") + 8)],
                     bib_ref=[(cite, cite + 3)])
    found = s2orc.passages(record)
    assert [(p.part, p.section, p.pages) for p in found] == [("body", "", ""), ("body", "2 Method", "")]
    assert found[0].text.endswith("As shown [1].") and found[0].embed_text.endswith("As shown.")
    assert found[1].text.endswith("Second paragraph.")


def test_s2orc_without_paragraphs_is_refused():
    with pytest.raises(P.EmptyBody):
        s2orc.passages(_record("Only a title", paragraph=[]))


def test_a_long_sentence_of_citations_only_is_cut_without_an_embed_text():
    marked = O + " ".join(["Smith 2020;"] * 200) + C
    found = P.cut([("body", P.sentences(marked))])
    assert len(found) == 2 and all(p.embed_text == "" for p in found)
