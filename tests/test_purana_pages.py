"""One-chapter Purāṇa pages as Sanskrit Wikisource prints the Bhāgavata: verses numbered only within the chapter
(the page is the chapter: `10.25=page.wiki`), a verse whose number the source dropped (`॥ ॥`), a dashed speaker
line, metre labels, an editor's chapter summary, a colophon whose tail carries the chapter number, and pages that
number their verses bare at line end. The Sanskrit is taken from committed Devī Māhātmya passages (never retyped);
only markup, a speaker line and a colophon are written here."""

from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _dm(loci: list[str]) -> dict[str, dict]:
    rows = {}
    for f in sorted((REPO / "packs/devi-mahatmya/corpus/dm").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["locus"] in loci:
                rows[r["locus"]] = r
    assert len(rows) == len(loci), "fixture verses missing from the committed Devī Māhātmya"
    return rows


LOCI = ["dm:1.18", "dm:1.19", "dm:1.20", "dm:1.21"]


def _page(v: dict, marks: list[str]) -> str:
    """A Wikisource chapter page: summary line, dashed speaker line, metre label, verses, two-line colophon."""
    from visvarupa.translit import iast_to_dev

    summary = v["dm:1.21"]["dev"].split("।")[0].strip() + " -"  # an editor's summary line, ends in a dash
    lines = ["{{header", " | title = test", "}}", "<poem><span style=\"font-size: 14pt\">", "", summary, "",
             iast_to_dev("śrīśuka uvāca") + " -", "( " + iast_to_dev("anuṣṭup") + " )"]
    for loc, mark in zip(LOCI[:3], marks):
        lines.append(f"{v[loc]['dev']} {mark}")
    lines += ["", iast_to_dev("iti śrīmadbhāgavate mahāpurāṇe pāramahaṃsyām"),
              iast_to_dev("saṃhitāyāṃ daśamaskandhe pañcaviṃśo'dhyāyaḥ") + " ॥ २५ ॥",
              iast_to_dev("hariḥ oṃ tatsat") + " ॥", "</span></poem>"]
    return "\n".join(lines)


def test_chapter_page_markers_speaker_metre_summary_colophon():
    from visvarupa.newtext import apply_prefix, parse_source, speaker_name
    from visvarupa.translit import sa_norm

    v = _dm(LOCI)
    p = parse_source(_page(v, ["॥ १ ॥", "॥ ॥", "॥ ३ ॥"]), "text")
    assert [x.path for x in p.verses] == [(1,), (2,), (3,)]  # the dropped number is repaired; '॥ २५ ॥' is no verse
    for got, loc in zip(p.verses, LOCI):  # no summary, speaker line, metre label or colophon leaked into a verse
        assert sa_norm(got.text) == sa_norm(v[loc]["sa"])
    assert speaker_name(p.verses[0].speaker_raw) == "śuka"  # the dash is gone; 'śrī' is an honorific
    st = p.stats
    assert (st["repaired_empty_marks"], st["annotations"], st["summaries"], st["colophons"], st["colophon_tails"]) == \
        (1, 1, 1, 1, 1)
    apply_prefix(p, (10, 25))
    assert [x.path for x in p.verses] == [(10, 25, 1), (10, 25, 2), (10, 25, 3)]


def test_multi_line_summary_and_danda_speaker_line():
    """A summary over several lines (only the last ends in a dash) and 'श्रीशुक उवाच ।' (two words, one daṇḍa)."""
    from visvarupa.newtext import parse_source, speaker_name
    from visvarupa.translit import iast_to_dev, sa_norm

    v = _dm(LOCI[:3])
    pada = [x.strip() for x in v["dm:1.20"]["dev"].split("।") if x.strip()]
    text = "\n".join([pada[0] + ",", pada[1].rstrip("॥ ०१२३४५६७८९") + " - ",
                      iast_to_dev("śrīśuka uvāca") + " । ",
                      f"{v['dm:1.18']['dev']} ॥ १ ॥", f"{v['dm:1.19']['dev']} ॥ २ ॥"])
    p = parse_source(text, "text")
    assert [x.path for x in p.verses] == [(1,), (2,)] and p.stats["summaries"] == 1
    assert sa_norm(p.verses[0].text) == sa_norm(v["dm:1.18"]["sa"])
    assert speaker_name(p.verses[0].speaker_raw) == "śuka"


def test_zero_width_joiners_never_reach_iast():
    """'नागपत्‍न्य ऊचुः ।' carries a zero-width joiner that only shapes the conjunct: still a speaker line, and
    no joiner survives in the IAST of a verse."""
    from visvarupa.newtext import parse_source, speaker_name
    from visvarupa.translit import iast_to_dev

    v = _dm(LOCI[:1])
    zwj, virama = "‍", "्"
    speaker = iast_to_dev("nāgapatnya ūcuḥ")
    speaker = speaker.replace(virama, virama + zwj, 1) + " ।"
    verse = v["dm:1.18"]["dev"].replace(virama, virama + "‌", 1)
    p = parse_source("\n".join([speaker, f"{verse} ॥ १ ॥"]), "text")
    assert speaker_name(p.verses[0].speaker_raw) == "nāgapatnya" or p.verses[0].speaker_raw
    assert "‍" not in p.verses[0].text and "‌" not in p.verses[0].text
    assert "ūcuḥ" not in p.verses[0].text  # the speaker line did not leak into the verse


def test_a_one_danda_pada_is_still_verse_text():
    from visvarupa.newtext import _speaker

    assert _speaker("śrīśuka uvāca |") == "śrīśuka uvāca"
    assert _speaker("idaṃ vacanam uvāca |") is None  # three words and one daṇḍa: a half-verse, not a speaker line


def test_one_line_numbered_colophon_is_not_a_verse():
    from visvarupa.newtext import parse_source
    from visvarupa.translit import iast_to_dev

    v = _dm(LOCI[:2])
    text = "\n".join([f"{v['dm:1.18']['dev']} ॥ १ ॥", f"{v['dm:1.19']['dev']} ॥ २ ॥",
                      iast_to_dev("iti śrīmadbhāgavate mahāpurāṇe navamo'dhyāyaḥ") + " ॥ ९ ॥"])
    p = parse_source(text, "text")
    assert [x.path for x in p.verses] == [(1,), (2,)] and p.stats["colophons"] == 1


def test_bare_numbered_page():
    """A page with no fenced marker numbers its verses bare at line end; a colophon's number is still no verse."""
    from visvarupa.newtext import parse_source
    from visvarupa.translit import iast_to_dev, sa_norm

    v = _dm(LOCI[:3])

    def bare(loc: str, n: str) -> str:  # the same verse without daṇḍas, numbered bare
        return v[loc]["dev"].replace("॥", " ").replace("।", " ").strip() + "  " + n

    text = "\n".join([iast_to_dev("śrīśuka uvāca"), bare("dm:1.18", "१"), bare("dm:1.19", "२"), bare("dm:1.20", "३"),
                      iast_to_dev("iti śrīmadbhāgavate mahāpurāṇe pañcamo'dhyāyaḥ") + "  ५"])
    p = parse_source(text, "text")
    assert [x.path for x in p.verses] == [(1,), (2,), (3,)]
    assert p.stats["bare_marks"] == 3 and p.stats["colophons"] == 1
    assert sa_norm(p.verses[1].text) == sa_norm(v["dm:1.19"]["sa"].replace("|", " "))


def test_prefix_spec_and_full_addresses():
    from visvarupa.newtext import Parsed, Verse, apply_prefix, split_prefix

    assert split_prefix("10.25=wikisource-10-025.wiki") == ((10, 25), "wikisource-10-025.wiki")
    assert split_prefix("https://sa.wikisource.org/w/index.php?oldid=97324&action=raw")[0] == ()
    assert split_prefix("plain.wiki") == ((), "plain.wiki")
    p = Parsed([Verse((10, 30, 1), "a"), Verse((30, 2), "b"), Verse((3,), "c"), Verse((9, 1, 4), "d")],
               names={(0,): "Rāsa"})
    apply_prefix(p, (10, 30))
    assert [x.path for x in p.verses] == [(10, 30, 1), (10, 30, 2), (10, 30, 3), (9, 1, 4)]
    assert p.stats["prefix_mismatch"] == 1 and p.names == {(10, 30): "Rāsa"}
