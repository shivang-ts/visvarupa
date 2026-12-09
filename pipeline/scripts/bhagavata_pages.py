"""Prepare the Bhāgavata Purāṇa's Sanskrit Wikisource pages for `visvarupa new-text` (0 LLM tokens).

Sanskrit Wikisource prints the Bhāgavata one adhyāya per page and numbers verses only within the chapter, and its
pages come from more than one transcription: some carry dropped numbers, shifted numbering, a second text inside a
verse, an editor's notes in another language. This script decides, by code, which chapters ship:

  fetch    every chapter page, pinned by revision id → data/raw/bhagavata-purana/*.wiki + FETCH.json (sha256)
  select   a chapter ships when (1) new-text's parser numbers its verses 1…N with no gap, duplicate or stray text,
           and (2) when GRETIL's e-text is present locally (data/raw/bhagavata-purana/gretil/, CC BY-NC-SA 4.0,
           reference only – never committed), its verse count matches and every verse reads like GRETIL's verse at
           the same address (letter similarity ≥ 60, and ≥ 85 for nine in ten verses: edition variants pass,
           a shift or an insertion does not). Writes SELECT.json, the `--from-text` list (pages.txt) and the pack's
           TODO_REPAIR.json (every withheld chapter, with the reason).

    python pipeline/scripts/bhagavata_pages.py fetch
    python pipeline/scripts/bhagavata_pages.py select
    uv run visvarupa new-text bhagavata-purana --id bhag --corpus bhp --levels skandha,adhyaya,shloka \\
        $(sed 's/^/--from-text /' data/raw/bhagavata-purana/pages.txt) --redistribute --licence "…"   # see README
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data/raw/bhagavata-purana"
PACK = ROOT / "packs/bhagavata-purana"
API = "https://sa.wikisource.org/w/api.php"
UA = {"User-Agent": "visvarupa-bhagavata/0.1 (https://github.com/HimanshuMohanty-Git24/visvarupa)"}
PREFIX = "श्रीमद्भागवतपुराणम्/"
CHAPTERS = {1: 19, 2: 10, 3: 33, 4: 31, 5: 26, 6: 19, 7: 15, 8: 24, 9: 24, 10: 90, 11: 31, 12: 13}
_DIG = str.maketrans("०१२३४५६७८९", "0123456789")
_PAGE = re.compile(r"श्रीमद्भागवतपुराणम्/(?:स्कन्धः|स्कन्दः|स्कंध|स्कन्ध)\s*([०-९0-9]+)/"
                   r"(?:(?:पूर्वार्धः|उत्तरार्धः)/)?अध्यायः\s*([०-९0-9]+)$")
_MARKS = re.compile(r"॥\s*[०-९0-9]+\s*॥")
GRETIL = RAW / "gretil/sa_bhAgavatapurANa.txt"


def _api(params: dict, post: bool = False) -> dict:
    params = {**params, "format": "json", "formatversion": "2"}
    body = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(API, data=body, headers=UA) if post else \
        urllib.request.Request(f"{API}?{body.decode()}", headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def fetch() -> None:
    """Every non-redirect chapter page; where a chapter has two pages (two spellings of 'skandha'), the one with
    more verse marks."""
    titles, cont = [], {}
    while True:
        d = _api({"action": "query", "list": "allpages", "apprefix": PREFIX, "aplimit": "500",
                  "apfilterredir": "nonredirects", **cont})
        titles += [p["title"] for p in d["query"]["allpages"]]
        if "continue" not in d:
            break
        cont = {"apcontinue": d["continue"]["apcontinue"]}
    pages: dict[tuple[int, int], list[str]] = defaultdict(list)
    for t in titles:
        m = _PAGE.match(t)
        if m:
            pages[(int(m[1].translate(_DIG)), int(m[2].translate(_DIG)))].append(t)
    missing = [f"{s}.{a}" for s, n in CHAPTERS.items() for a in range(1, n + 1) if (s, a) not in pages]
    if missing:
        sys.exit(f"chapters with no page: {missing}")
    revs: dict[str, dict] = {}
    want = sorted({t for ts in pages.values() for t in ts})
    for i in range(0, len(want), 40):  # POST: forty Devanāgarī titles overflow a GET URL
        d = _api({"action": "query", "prop": "revisions", "titles": "|".join(want[i:i + 40]),
                  "rvprop": "ids|timestamp|content", "rvslots": "main"}, post=True)
        revs.update({p["title"]: p["revisions"][0] for p in d["query"]["pages"] if "revisions" in p})
        time.sleep(1)
    RAW.mkdir(parents=True, exist_ok=True)
    record, choices = [], []
    for (s, a), ts in sorted(pages.items()):
        ranked = sorted(ts, key=lambda t: -len(_MARKS.findall(revs[t]["slots"]["main"]["content"])))
        t, r = ranked[0], revs[ranked[0]]
        data = r["slots"]["main"]["content"].encode("utf-8")
        name = f"wikisource-{s:02d}-{a:03d}-oldid{r['revid']}.wiki"
        (RAW / name).write_bytes(data)
        record.append({"chapter": f"{s}.{a}", "file": name, "title": t, "oldid": r["revid"],
                       "timestamp": r["timestamp"], "sha256": hashlib.sha256(data).hexdigest()})
        if len(ranked) > 1:
            choices.append({"chapter": f"{s}.{a}", "chosen": t, "others": ranked[1:]})
    (RAW / "FETCH.json").write_text(json.dumps({
        "source": "https://sa.wikisource.org", "licence": "CC BY-SA 4.0 (Wikisource transcription); underlying "
        "text public domain", "pages": record, "duplicate_choices": choices}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    print(json.dumps({"pages": len(record), "duplicates_resolved": len(choices)}))


# ------------------------------------------------------------------------------------------------ select
def _letters(s: str) -> str:
    s = unicodedata.normalize("NFC", s.lower()).replace("ṁ", "ṃ")
    s = re.sub(r"['’‘ऽ]", "", s)
    s = re.sub(r"[^a-zāīūṛṝḷḹṃḥṅñṭḍṇśṣ]", "", s)
    s = re.sub(r"[ṅñṇnm](?=[kgcjṭḍtdpb])", "ṃ", s)  # class nasal vs anusvāra: spelling, not a reading
    return re.sub(r"r([kgcjṭḍtdpbmyv])\1", r"r\1", s)  # 'arddha' / 'ardha'


def _gretil() -> dict[tuple[int, int, int], str]:
    """GRETIL's verses by address, for comparison only: speaker phrases dropped (ours carry the speaker apart),
    '_1/_2' parts joined, and the first half its plain-text export repeats in long metres kept once."""
    g = GRETIL.read_text(encoding="utf-8")
    g = g[g.find("# Text"):]
    g = re.sub(r"bhp_\d{2}\.\d{2}\.\d{3}/0[^\n/]{0,60}?(?:uvāca|ūcuḥ|ūcatuḥ)", " ", g)
    out: dict[tuple[int, int, int], str] = {}
    pos = 0
    for m in re.finditer(r"//\s*bhp_(\d{2})\.(\d{2})\.(\d{3})(?:_\d)?\*?\s*//", g):
        k = (int(m[1]), int(m[2]), int(m[3]))
        out[k] = out.get(k, "") + " " + g[pos:m.start()]
        pos = m.end()
    for k, v in out.items():
        parts = v.split("&")
        if len(parts) > 1 and _letters(parts[0])[:20] and _letters(parts[1])[:20] == _letters(parts[0])[:20]:
            out[k] = "&".join(parts[1:])
    return out


def select() -> None:
    sys.path.insert(0, str(ROOT / "pipeline"))
    from rapidfuzz.fuzz import ratio
    from visvarupa.newtext import apply_prefix, parse_source

    fetched = json.loads((RAW / "FETCH.json").read_text(encoding="utf-8"))
    gret = _gretil() if GRETIL.exists() else None
    gcount = Counter(k[:2] for k in gret) if gret else Counter()
    include, withheld = [], {}
    for pg in fetched["pages"]:
        s, a = map(int, pg["chapter"].split("."))
        p = parse_source((RAW / pg["file"]).read_text(encoding="utf-8"), "text")
        apply_prefix(p, (s, a))
        nums = [v.path[2] for v in p.verses if len(v.path) == 3 and v.path[:2] == (s, a)]
        why = None
        if not nums:
            why = "no verses parsed"
        elif p.stats["prefix_mismatch"]:
            why = f"{p.stats['prefix_mismatch']} verse marks address another chapter"
        elif p.stats["duplicate_addresses"]:
            why = f"{p.stats['duplicate_addresses']} verse numbers repeat"
        elif nums != list(range(1, len(nums) + 1)):
            br = next(i for i, n in enumerate(nums) if n != i + 1)
            why = f"verse numbering runs {nums[max(0, br - 2):br + 3]} where 1…N is expected"
        elif p.stats["dropped_lines"] > 2:
            why = f"{p.stats['dropped_lines']} lines of text fall outside any verse"
        elif gret is not None:
            scores = [ratio(_letters(v.text), _letters(gret.get(v.path, ""))) for v in p.verses]
            low = [i + 1 for i, x in enumerate(scores) if x < 60]
            if len(nums) != gcount[(s, a)]:
                why = f"{len(nums)} verses here, {gcount[(s, a)]} in GRETIL"
            elif low:
                why = f"verse(s) {low[:5]} do not read like GRETIL's (shifted or inserted text)"
            elif sum(1 for x in scores if x >= 85) < 0.9 * len(scores):
                why = "fewer than nine in ten verses read like GRETIL's"
        if why:
            withheld[pg["chapter"]] = why
        else:
            include.append(f"{s}.{a}={pg['file']}")
    (RAW / "pages.txt").write_text("".join(f"{x.split('=')[0]}=data/raw/bhagavata-purana/{x.split('=', 1)[1]}\n"
                                           for x in include), encoding="utf-8")
    (RAW / "SELECT.json").write_text(json.dumps({"verified_against_gretil": gret is not None, "include": include,
                                                 "withheld": withheld}, ensure_ascii=False, indent=1) + "\n",
                                     encoding="utf-8")
    items = [{"id": f"bhag:chapter/{c}", "kind": "source-repair",
              "note": f"Wikisource page withheld: {why}. Fix the page on Wikisource (or add a verified source), "
                      "then re-run pipeline/scripts/bhagavata_pages.py fetch + select and new-text --refresh."}
             for c, why in sorted(withheld.items(), key=lambda kv: tuple(map(int, kv[0].split("."))))]
    items.append({"id": "bhag:gloss", "kind": "gloss-gap",
                  "note": "No public-domain Indian English translation of the Bhāgavata is available as text: "
                          "M.N. Dutt (Calcutta, 1895) is not digitised; Chatterjee (1895) is page images of "
                          "skandha 1–2 only. Study renderings (visvarupa gloss, status review) cover 10.8–9, "
                          "10.15–16, 10.24–25 and 10.80–81; every other verse has no English yet."})
    items.append({"id": "bhag:speakers", "kind": "speaker-turns",
                  "note": "Speaker turns come from the page's speaker lines and run until the next one. This "
                          "edition often does not mark the narrator's return (e.g. Śuka resumes at 10.81.5 after "
                          "'śrībhagavān uvāca') or a speech introduced in prose (Indra in 10.25.3–7), so some "
                          "turns overreach. The extraction queue's speakers[] resolves them; the study renderings "
                          "follow the Sanskrit's own persons, never the turn label."})
    items.append({"id": "bhag:extraction", "kind": "extraction",
                  "note": "Only hub tags and speaker turns so far. Figures, places and events of the Bhāgavata "
                          "(Yaśodā, Nanda, Kāliya, Govardhana, the brāhmaṇa friend of 10.80–81 …) come from "
                          "`visvarupa queue build bhagavata-purana`; skandha 10 first."})
    items.append({"id": "bhag:readings", "kind": "source-readings",
                  "note": "Readings the translators flagged as likely source slips (rendered by sense, worth a "
                          "check against an edition): 10.16.12 'yāsannabhaya' (āsanna-bhaya), 10.80.4 "
                          "'ubhayaliṅgamānaṃ ettad' (ānamet tad), 10.80.38 'bhṛśamtatra … mahur', 10.81.21 "
                          "'niyagṛha' (nija-), 10.81.22 'kamuda' (kumuda), 10.81.31 'ratnadīpā' (-dīpān), "
                          "10.25.22 '-mānasaḥ' (-mānasāḥ), 10.8.29 'bhinnatti' (bhinatti)."})
    if PACK.exists():
        (PACK / "TODO_REPAIR.json").write_text(json.dumps({"count": len(items), "items": items},
                                                          ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    by_book = Counter(int(c.split(".")[0]) for c in withheld)
    print(json.dumps({"chapters_included": len(include), "chapters_withheld": len(withheld),
                      "withheld_by_skandha": dict(sorted(by_book.items())),
                      "verified_against_gretil": gret is not None}, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["fetch", "select"])
    {"fetch": fetch, "select": select}[ap.parse_args().command]()
