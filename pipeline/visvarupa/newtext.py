"""`visvarupa new-text <slug>`: add a Sacred Text in one command, already wired into the canon (0 LLM tokens).

1. Scaffold a contract-valid pack (as `new-pack`: manifest, ontology, spine, alias registry, TODO, README).
2. With `--from-text FILE|URL` (repeatable: a text split over several pages is read in order), ingest the text:
   * plain text with verse markers at line end: `॥ 1.2 ॥`, `|| 1.2 ||`, `।। 1.2 ।।`, `// 1.2 //` or `॥१- २॥` (GRETIL /
     Wikisource styles; Devanāgarī or ASCII digits, an optional siglum such as `// YS_1.2 //`). Lines since the
     previous marker form the verse. A marker that drops its chapter (`॥ १५ ॥` among `॥ १.१४ ॥`) inherits the
     chapter of the verse before it (counted as `repaired`).
   * MediaWiki source (Wikisource `action=raw`): templates, `<ref>` notes, tags and links are stripped by code;
     headings and `iti … adhyāyaḥ` colophons close a chapter (a colophon's `X nāma …` names it) and never leak
     into a verse.
   * speaker lines (`janaka uvāca`, `ṛṣir uvāca`, `devā ūcuḥ` …) are not verse text: they open a speaker turn
     (`passage.speaker`, `segments.jsonl`, SPOKE edges when the name resolves to a figure of the canon; the
     verbatim line stays in `passage.props.speaker_raw`).
   * `.tsv` (`1.2<TAB>verse text`), `.jsonl` (`{"path": "1.2", "text": "…"}`) or DCS `.conllu`
     (`## chapter: X, 3` + `# sent_counter = 7` → 3.7; CC BY 4.0, the best-licensed Sanskrit corpus).
   `--renumber-top` numbers the top level 1…N in order of appearance (a text embedded in a larger work, e.g.
   Mārkaṇḍeya Purāṇa 81–93 → Devī Māhātmya 1–13; the source number stays in the unit name).
   Devanāgarī → IAST by deterministic transliteration (never retyped). The spine comes from the verse addresses.
   The source goes into `manifest.sources[]` with its sha256. Passages are committed only with `--redistribute`
   (licences are data: an unclear licence stays local in data/raw/<slug>/, which is gitignored).
3. `--gloss FILE|URL` (repeatable): a public-domain *Indian* translation printed verse by verse with its Sanskrit
   (Devanāgarī line closed by `॥N॥`, then `N. English …`). Each English item is aligned to the verse whose Sanskrit
   it reprints (letter-stream similarity, in order), never by the translator's numbering alone, and ships as
   `passage.en` (or `gloss/<id>/` when the Sanskrit stays local).
4. Deterministic tagging against the shared hubs (curated + bridges/hubs.json): every exact inflected form of a hub
   name in a verse → a pack node for that figure / place / idea (first mention cited, quote cut from the verse)
   and a verse → node MENTIONS edge. A surface form claimed by two hubs is skipped (ambiguity is never merged).
5. `visvarupa build-bridges` then joins those nodes to the hubs: the new text is linked into the canon.

`--refresh` re-ingests an existing pack in place: only the files new-text generates are rewritten (spine, passages,
hub-linked nodes, mentions, speaker turns, its own sources); README, TODO, ontology and every agent-extracted
`extracted-*` file are kept. The contributor's agent adds the rest through `visvarupa queue build <slug>`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from .newpack import ID_RE, SLUG_RE, new_pack
from .translit import dev_to_iast, iast_to_dev, iso_to_iast, sa_norm, slugify
from .util import read_json, read_jsonl, repo_root, write_json, write_jsonl

_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUM = r"[0-9०-९]+(?:\s*[.,:\-]\s*[0-9०-९]+)*"
_FENCE = r"(?:\|\||//|॥|।।)"
_MARK = re.compile(rf"{_FENCE}\s*(?:[A-Za-z][A-Za-z_\-]*[ _]?)?({_NUM})\s*{_FENCE}\s*$")
_EMPTY_MARK = re.compile(rf"{_FENCE}\s*{_FENCE}\s*$")  # '॥ ॥': a verse whose number the source dropped
_BARE_MARK = re.compile(r"(?<=\S)\s+([0-9०-९]{1,3})\s*$")  # 'text  12': only in a source with no fenced marker
_ANNOTATION = re.compile(r"\(\s*[^()|॥।]{1,40}?\s*\)")  # a line that is only '( अनुष्टुप् )': a metre label
_SUMMARY_END = re.compile(r"\s[-–—]\s*$")  # 'गोवर्धनधारणम् -': an editor's chapter summary before the first verse
_PREFIXED = re.compile(r"^([0-9]+(?:\.[0-9]+)*)=(.+)$")  # '10.25=page.wiki': the unit address of a one-chapter page
_DEVA = re.compile(r"[ऀ-ॿ]")
_TOKEN = re.compile(r"[a-zāīūṛṝḷḹṃṁḥṅñṭḍṇśṣ'’]+")
DEFAULT_LEVELS = {1: ["verse"], 2: ["chapter", "verse"], 3: ["book", "chapter", "verse"],
                  4: ["book", "part", "chapter", "verse"]}
HUB_KINDS = {"concept", "person", "place"}
MIN_FORM = 4  # letters; shorter inflected forms are too often ordinary words
HEAD = "\x01"  # sentinel prefix: a heading line (closes the chapter's verse buffer)
GEN_NOTE = "ingested by visvarupa new-text"  # marks the manifest sources new-text owns (rewritten on --refresh)


@dataclass
class Verse:
    path: tuple[int, ...]
    text: str  # IAST
    speaker_raw: str | None = None  # verbatim IAST of the "X uvāca" line that opened this verse's turn


@dataclass
class Parsed:
    verses: list[Verse]
    names: dict[tuple[int, ...], str] = field(default_factory=dict)  # unit path → name (headings / colophons)
    stats: Counter = field(default_factory=Counter)


# ------------------------------------------------------------------------------------------------ cleaning
def _strip_templates(s: str) -> str:
    prev = None
    while prev != s:  # innermost first, so nested templates go too
        prev = s
        s = re.sub(r"\{\{[^{}]*\}\}", "", s, flags=re.S)
    return s


def clean_wikitext(raw: str) -> str:
    """MediaWiki source → plain lines. Headings and bold title lines become `HEAD` lines; `; term` lines lose their
    marker. Only markup is removed – the text between it is never touched."""
    s = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    s = re.sub(r"<ref[^>]*/>", "", s)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S)
    s = _strip_templates(s)
    s = re.sub(r"\[\[[^\]|]*:[^\]]*\]\]", "", s)  # [[Category:…]], [[File:…]], interwiki
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\[https?://[^\]]*\]", "", s)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</?[A-Za-z][^>]*>", "", s)
    out = []
    for line in s.splitlines():
        t = line.strip()
        m = re.fullmatch(r"(=+)\s*(.*?)\s*\1", t)
        if m:
            out.append(HEAD + m[2])
            continue
        if t.startswith("'''") or (t.startswith("''") and t.endswith("''")):
            out.append(HEAD + t.strip("' "))
            continue
        if t.startswith(";"):
            t = t.lstrip("; ").strip()
            out.append(t if _speaker(_to_iast(t)) else HEAD + t)
            continue
        out.append(t.replace("'''", "").replace("''", ""))
    return "\n".join(out)


def _looks_wiki(raw: str) -> bool:
    return bool(re.search(r"\{\{|<poem|<br\s*/?>|^=+[^=\n]+=+\s*$|\[\[", raw, re.M))


# ------------------------------------------------------------------------------------------------ parsing
def _to_iast(s: str) -> str:
    # zero-width (non-)joiners only shape Devanāgarī conjuncts ('पत्‍नी'); in IAST they are invisible noise that
    # breaks search, quotes and speaker lines ('nāgapat‍nya ūcuḥ')
    s = s.strip().replace("\u200d", "").replace("\u200c", "")
    if _DEVA.search(s):
        s = s.replace("॥", "||").replace("।", "|")
        return dev_to_iast(s)
    return iso_to_iast(s)


def _path_of(p: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.split(r"\s*[.,:\-]\s*", p.translate(_DEV_DIGITS).strip()) if x)


_SPK = re.compile(r"^(?:śrī\s*)?(?P<who>[a-zāīūṛṝḷṃṅñṭḍṇśṣḥ ]{1,40}?)\s*(?P<verb>uvāca|ūvāca|ovāca|auvāca|ūcuḥ|ūcatuḥ)$")


def _speaker(iast_line: str) -> str | None:
    """'janaka uvāca ||' / 'ṛṣiruvāca' / 'devā ūcuḥ' → the speaker line itself (normalised), else None.
    A half-verse ends in a single daṇḍa and is never a speaker line; nor is a line of more than three words."""
    t = iast_line.strip()
    # a pāda of eight syllables can end in one daṇḍa; 'śrīśuka uvāca |' (two words) is too short to be one
    if len(t.split()) > 3 or (re.search(r"(?<!\|)\|\s*$", t) and len(t.rstrip(" |").split()) > 2):
        return None
    t = re.sub(r"[|/\s\-–—]+$", "", t).strip().lower()  # 'śrīśuka uvāca -': some editions dash the speaker line
    return t if _SPK.match(t) else None


def speaker_name(line: str) -> str:
    """Undo the sandhi of a speaker line: ṛṣir uvāca → ṛṣi · devy uvāca → devī · rājovāca → rājā · brahmovāca →
    brahmā · devā ūcuḥ → devāḥ · śrībhagavān uvāca → bhagavān."""
    m = _SPK.match(line)
    if not m:
        return line
    who, verb = m["who"].strip(), m["verb"]
    if verb in ("ovāca", "auvāca"):
        who += "ā"
    elif who.endswith("r"):
        who = who[:-1]
    elif who.endswith("y"):
        who = who[:-1] + "ī"
    elif who.endswith("v"):
        who = who[:-1] + "u"
    if verb.startswith("ūc") and who.endswith("ā"):
        who += "ḥ"
    return who


_NAMA = re.compile(r"([a-zāīūṛṝṃṅñṭḍṇśṣḥ'’-]+?)\s*nām[aā]")  # 'raktabījavadhonāmāṣṭā…': nāma fuses forward
_HALF = re.compile(r"(?<!\|)\|\s*$")  # a line closed by a single daṇḍa is a half-verse
_ORDINAL = re.compile(r"^(?:atha\s+)?(?:prathama|dvitīya|tṛtīya|caturtha|pañcama|ṣaṣṭha|saptama|aṣṭama|navama|"
                      r"daśama)[a-zāḥṃ]*(?:\s+|$)")


def _is_colophon(iast: str) -> bool:
    """`iti … nāma … 'dhyāyaḥ` / `iti … samāptā` – never a pāda that merely begins with *iti*."""
    t = iast.strip().lower().lstrip("| ")
    return t.startswith("iti") and not _HALF.search(t) and bool(  # 'dyāyaḥ: a source typo still closes a chapter
        re.search(r"(?:a|')dh?yāy|nāma|samāpt|prakaraṇ|pādaḥ|purāṇe|saṃhitāyām|manvantare", t))


def _is_heading(iast: str) -> bool:
    """A bare chapter heading line: `dvyaśītitamo'dhyāyaḥ- 82`, `adhyāyaḥ 3`, `samādhipādaḥ`."""
    t = iast.strip().lower()
    return len(t.split()) <= 5 and not t.startswith("iti") and bool(
        re.search(r"(?:(?:a|')dhyāyaḥ|prakaraṇam|pādaḥ)\s*[-–]?\s*[0-9]*\s*\|*\s*$", t))


def _tidy_name(s: str) -> str:
    """'prathamaḥ samādhipādaḥ' → 'Samādhipāda' · 'madhukaiṭabhavadho' → 'Madhukaiṭabhavadha'."""
    n = _ORDINAL.sub("", s.strip(" |'’-").lower()).strip()
    n = re.sub(r"(?:o|aḥ|am|aṃ)$", "a", n)
    n = re.sub(r"(?:ir|iḥ)$", "i", n)
    n = re.sub(r"(?:ur|uḥ)$", "u", n)
    return n[:1].upper() + n[1:]  # "" for a heading that is only an ordinal ('prathamaḥ')


def _colophon_name(iast: str) -> str | None:
    m = _NAMA.search(iast)
    if not m:
        return None
    n = _tidy_name(m[1])
    return n if len(n) >= 4 else None


def _parse_conllu(raw: str, st: Counter) -> list[Verse]:
    out, chap, text = [], None, None
    for line in raw.splitlines():
        if line.startswith("## chapter:"):
            m = re.search(r"(\d+)\s*$", line)
            chap = int(m[1]) if m else (chap or 0) + 1
        elif line.startswith("# text ="):
            text = line.split("=", 1)[1].strip()
        elif line.startswith("# sent_counter =") and text is not None:
            n = int(line.split("=", 1)[1])
            if out and out[-1].path == ((chap,) if chap else ()) + (n,):
                out[-1].text += " " + text  # sub-sentences of one verse
            else:
                out.append(Verse(((chap,) if chap else ()) + (n,), text))
            text = None
    st["conllu_verses"] += len(out)
    return out


def parse_source(raw: str, kind: str) -> Parsed:
    """→ verses in document order (paths as the source numbers them), unit names, and parse statistics."""
    st: Counter = Counter()
    names: dict[tuple[int, ...], str] = {}
    out: list[Verse] = []
    _named_pending: list[tuple[int, str, bool]] = []  # (verse index, chapter name, from a colophon?)
    if kind == "jsonl":
        for line in raw.splitlines():
            if line.strip():
                r = json.loads(line)
                p = r.get("path") or str(r.get("locus", "")).split(":")[-1]
                t = r.get("text") or r.get("sa") or r.get("dev") or ""
                out.append(Verse(_path_of(p), _to_iast(t)))
    elif kind == "tsv":
        for line in raw.splitlines():
            if "\t" in line:
                p, t = line.split("\t", 1)
                if re.fullmatch(_NUM, p.strip()):
                    out.append(Verse(_path_of(p.strip()), _to_iast(t)))
    elif kind == "conllu":
        out = _parse_conllu(raw, st)
    else:
        if _looks_wiki(raw):
            raw = clean_wikitext(raw)
            st["wikitext"] = 1
        # a source without a single fenced marker numbers its verses bare at line end ('text  12')
        bare = not any(_MARK.search(x.strip()) or _EMPTY_MARK.search(x.strip()) for x in raw.splitlines())
        buf: list[str] = []
        spk: str | None = None
        pending_name: str | None = None
        colophon: str | None = None  # IAST of an open colophon: its numbered tail ('…'dhyāyaḥ ॥ 25 ॥) is no verse
        colophon_named = False
        # chapter names are tied to verse positions and resolved to units after marker repair (a colophon can
        # follow a verse whose marker dropped its chapter): (verse index, name, overrides a heading's name?)
        named: list[tuple[int, str, bool]] = []
        for line in raw.splitlines():
            if line.startswith(HEAD):  # a heading closes the buffer; a named heading names the next chapter
                if buf:
                    st["dropped_lines"] += len(buf)
                buf = []
                colophon = None
                h = _to_iast(line[1:]).strip(" |")
                tidy = _tidy_name(h) if h and not re.search(r"[0-9]", h) else ""
                pending_name = tidy or pending_name
                continue
            t = line.strip()
            if not t:
                continue
            if re.fullmatch(r"[0-9]+(\s*\([0-9]+\))?", t):  # alternate-edition chapter numbers ("81(78)")
                continue
            if _ANNOTATION.fullmatch(t):  # '( अनुष्टुप् )': the editor's metre label, not verse text
                st["annotations"] += 1
                continue
            if not _MARK.search(t) and _is_heading(_to_iast(t)):
                if buf:
                    st["dropped_lines"] += len(buf)
                buf = []
                st["headings"] += 1
                continue
            if bare:
                m = None if _is_colophon(_to_iast(t)) else _BARE_MARK.search(t)
                empty = None
            else:
                m = _MARK.search(t)
                empty = None if m else _EMPTY_MARK.search(t)
            head = _to_iast(t[:m.start()]) if m else ""
            one_line = bool(m) and colophon is None and _is_colophon(head)  # 'iti … 'dhyāyaḥ ॥ 1 ॥' on one line
            if one_line or (m and colophon is not None and re.search(r"(?:a|')dh?yāy", head)):
                # a numbered colophon ('…pañcaviṃśo'dhyāyaḥ ॥ २५ ॥' after its 'iti …' line) closes the chapter;
                # its number is the chapter's, never a verse's
                st["colophons" if one_line else "colophon_tails"] += 1
                if buf and one_line:
                    st["dropped_lines"] += len(buf)
                n = None if colophon_named and not one_line else _colophon_name(f"{colophon or ''} {head}".lower())
                if n and out:
                    named.append((len(out) - 1, n, True))
                buf, colophon = [], None
                continue
            if m or empty:
                hit = m or empty
                buf.append(t[:hit.start()])
                text = " ".join(x.strip() for x in buf if x.strip())
                if text:
                    if m:
                        path = _path_of(m.group(1))
                        if bare:
                            st["bare_marks"] += 1
                    else:  # '॥ ॥': the number the source dropped is the previous verse's plus one
                        path = (*out[-1].path[:-1], out[-1].path[-1] + 1) if out else (1,)
                        st["repaired_empty_marks"] += 1
                    v = Verse(path, _to_iast(text).rstrip(" |/"), spk)
                    if pending_name:
                        named.append((len(out), pending_name, False))
                        pending_name = None
                    out.append(v)
                buf, spk, colophon = [], None, None
                continue
            iast = _to_iast(t)
            sp = _speaker(iast)
            if sp:
                if buf:  # a speaker line inside a verse is a stray pāda; keep the text, start the turn after it
                    st["speaker_mid_verse"] += 1
                spk = sp
                st["speaker_lines"] += 1
                continue
            if _is_colophon(iast):
                st["colophons"] += 1
                if buf:
                    st["dropped_lines"] += len(buf)
                buf = []
                n = _colophon_name(iast.lower())
                if n and out:
                    named.append((len(out) - 1, n, True))
                colophon, colophon_named = iast, bool(n)
                continue
            if (not out or colophon is not None) and spk is None and _SUMMARY_END.search(t):
                # 'कोपान् … गोवर्धनधारणम् -': an editor's summary of the chapter to come, on one line or several,
                # before its first verse and its first speaker line
                st["summaries"] += 1
                buf = []
                continue
            buf.append(t)
        if buf:
            st["dropped_lines"] += len(buf)  # trailing title / end-colophon lines after the last verse
        _named_pending.extend(named)
    # a marker that dropped its chapter (॥ १५ ॥ among ॥ १.१४ ॥) inherits the chapter of the verse before it
    depth = Counter(len(v.path) for v in out).most_common(1)[0][0] if out else 0
    for i, v in enumerate(out):
        if 0 < len(v.path) < depth and i > 0 and len(out[i - 1].path) == depth:
            v.path = out[i - 1].path[:depth - len(v.path)] + v.path
            st["repaired"] += 1
    for i, n, colophon in _named_pending:  # a colophon's 'X nāma' beats a heading's name for the same chapter
        unit = out[i].path[:-1] or (0,)
        if colophon:
            names[unit] = n
        else:
            names.setdefault(unit, n)
    seen: set[tuple[int, ...]] = set()
    uniq = []
    for v in out:  # a repeated address keeps its first verse
        if v.path and v.path not in seen:
            seen.add(v.path)
            uniq.append(v)
        else:
            st["duplicate_addresses"] += 1
    return Parsed(uniq, names, st)


def parse_text(raw: str, kind: str) -> list[tuple[tuple[int, ...], str]]:
    """→ [(numeric path, IAST verse text)] in document order. Paths are as the source numbers them."""
    return [(v.path, v.text) for v in parse_source(raw, kind).verses]


def renumber_top(parsed: Parsed) -> dict[int, int]:
    """Top-level numbers → 1…N in order of appearance (embedded texts keep their host's chapter numbers)."""
    order: dict[int, int] = {}
    for v in parsed.verses:
        if len(v.path) > 1:
            order.setdefault(v.path[0], len(order) + 1)
    for v in parsed.verses:
        if len(v.path) > 1:
            v.path = (order[v.path[0]], *v.path[1:])
    parsed.names = {((order.get(k[0], k[0]),) + k[1:]) if k else k: n for k, n in parsed.names.items()}
    return order


def build_spine(corpus: str, levels: list[str], verses: list[tuple[tuple[int, ...], str]],
                names: dict | None = None) -> tuple[dict, list]:
    """Spine units from verse paths. A one-level source (sūtras numbered 1…N) becomes unit "1"."""
    depth = len(levels)
    rows = []
    for p, t in verses:
        if len(p) == 1 and depth == 2:
            p = (1, *p)
        if len(p) != depth:
            raise ValueError(f"verse address {'.'.join(map(str, p))} has {len(p)} parts; levels {levels} expect "
                             f"{depth} (pass --levels)")
        rows.append((p, t))
    by_unit: dict[tuple[int, ...], list[int]] = defaultdict(list)
    for p, _ in rows:
        by_unit[p[:-1]].append(p[-1])
    units = []
    for u in sorted(by_unit):
        vs = sorted(set(by_unit[u]))
        unit = {"path": ".".join(map(str, u))}
        unit.update({"n": len(vs)} if vs == list(range(1, len(vs) + 1)) else {"verses": [str(v) for v in vs]})
        if names and names.get(u):
            unit["name"] = names[u]
        units.append(unit)
    books = {} if depth < 3 else {str(b): f"{levels[0].capitalize()} {b}" for b in sorted({u[0] for u in by_unit})}
    spine = {"corpus": corpus, "levels": levels, "units": units, "sections": [], "books": books}
    return spine, [(f"{corpus}:{'.'.join(map(str, p))}", t) for p, t in rows]


# ------------------------------------------------------------------------------------------------ gloss (PD English)
_EN_ITEM = re.compile(r"^\s*(\d+)\.\s+(.+?)\s*$")


def parse_gloss(raw: str) -> list[tuple[str, int, str]]:
    """A translation printed sūtra by sūtra: a Devanāgarī line closed by `॥N॥`, then `N. English`. → [(IAST anchor,
    N, English)] in order. Commentary between items is not taken."""
    if _looks_wiki(raw):
        raw = clean_wikitext(raw)
    items, anchor = [], None
    for line in raw.splitlines():
        t = line.strip().lstrip(HEAD)
        if not t:
            continue
        if _DEVA.search(t) and _MARK.search(t):
            anchor = _to_iast(t[:_MARK.search(t).start()])
            continue
        m = _EN_ITEM.match(t)
        if m and anchor is not None:
            items.append((anchor, int(m[1]), re.sub(r"\s+", " ", m[2])))
            anchor = None
    return items


def align_gloss(items: list[tuple[str, int, str]], loci: list[tuple[str, str]], min_ratio: float = 0.55
                ) -> tuple[dict[str, dict], Counter]:
    """Each English item → the verse whose Sanskrit it reprints. Monotonic: the search starts after the previous
    match and looks a few verses ahead, so an edition that splits or merges a sūtra never shifts the rest."""
    keys = [sa_norm(t) for _, t in loci]
    out: dict[str, dict] = {}
    st: Counter = Counter()
    pos = 0
    for anchor, n, en in items:
        a = sa_norm(anchor)
        best, bi = 0.0, None
        for j in range(max(0, pos - 1), min(len(loci), pos + 8)):
            r = SequenceMatcher(None, a, keys[j], autojunk=False).ratio()
            if r > best:
                best, bi = r, j
        if bi is None or best < min_ratio:
            st["unaligned"] += 1
            continue
        loc = loci[bi][0]
        if loc in out:  # the edition splits this sūtra in two: both halves of the English stay together
            out[loc]["en"] += " " + en
            out[loc]["refs"].append(n)
            st["merged"] += 1
        else:
            out[loc] = {"en": en, "refs": [n], "score": round(best, 3)}
            st["aligned"] += 1
        pos = bi + 1
    st["verses_without_gloss"] = len(loci) - len(out)
    return out, st


# ------------------------------------------------------------------------------------------------ hub lexicon
def hub_lexicon(root: Path) -> dict[str, tuple[str, str, str]]:
    """surface form → (hub id, kind, label) from the curated hubs and bridges/hubs.json; forms claimed by two hubs
    are dropped."""
    from .bridges import HUBS, LEXICON_EXCLUDE
    from .itihasa.tag import STOPWORDS, inflect, tok_norm

    entries: list[tuple[str, str, str, list[str]]] = [(f"canon:{k}/{s}", k, lab, keys) for k, s, lab, keys, _ in HUBS]
    hp = root / "bridges/hubs.json"
    if hp.exists():
        for h in read_json(hp)["hubs"]:
            if h["kind"] in HUB_KINDS:
                entries.append((h["id"], h["kind"], h["label"], h.get("keys") or [h["label"]]))
    owners: dict[str, set[str]] = defaultdict(set)
    meta: dict[str, tuple[str, str, str]] = {}
    for hid, kind, label, keys in entries:
        if kind not in HUB_KINDS:
            continue
        meta[hid] = (hid, kind, label)
        for k in keys:
            k = re.sub(r"\s*\([^()]*\)\s*$", "", k).strip()
            if " " in k or "," in k or not k:
                continue
            for f in inflect(k.lower()):
                if len(f) >= MIN_FORM and f not in STOPWORDS:
                    owners[tok_norm(f)].add(hid)
    excl = {tok_norm(f) for f in LEXICON_EXCLUDE}
    return {f: meta[next(iter(h))] for f, h in owners.items() if len(h) == 1 and f not in excl}


def tag_hubs(pid: str, loci: list[tuple[str, str]], lex: dict) -> tuple[list[dict], list[dict], list[dict]]:
    from .itihasa.tag import tok_norm

    first: dict[str, tuple[str, str]] = {}
    count: Counter = Counter()
    edges: dict[tuple[str, str], str] = {}
    hub_of: dict[str, tuple[str, str, str]] = {}
    forms: dict[str, set[str]] = defaultdict(set)
    for loc, text in loci:
        for m in _TOKEN.finditer((text or "").lower()):
            hit = lex.get(tok_norm(m.group()))
            if not hit:
                continue
            hid, kind, _ = hit
            nid = f"{pid}:{kind}/{hid.split('/', 1)[1]}"
            q = m.group().strip("'’")
            hub_of[nid] = hit
            forms[nid].add(q)
            if (loc, nid) not in edges:
                edges[(loc, nid)] = q
                count[nid] += 1
            first.setdefault(nid, (loc, q))
    nodes = [{"id": nid, "kind": hub_of[nid][1], "label": hub_of[nid][2], "basis": "text",
              "prov": [{"locus": first[nid][0], "quote": first[nid][1], "by": "new-text"}],
              "props": {"layer": "structural", "discovered": "new-text:hub-lexicon", "hub": hub_of[nid][0],
                        "mentions": count[nid]}} for nid in sorted(first)]
    m_edges = [{"s": loc, "p": "MENTIONS", "t": nid, "basis": "derived", "status": "auto",
                "prov": [{"locus": loc, "quote": q, "by": "new-text"}],
                "props": {"layer": "structural", "method": "hub-lexicon"}} for (loc, nid), q in edges.items()]
    reg = [{"id": n["id"], "label": n["label"], "kind": n["kind"], "aliases": [
        {"a": f, "t": "inflected", "lang": "sa"} for f in sorted(forms[n["id"]]) if f != n["label"].lower()]}
           for n in nodes]
    return nodes, m_edges, reg


def edge_loci(paths) -> dict[str, str]:
    """node id → the first verse an edge of these files cites for it (provenance for a node another layer keeps)."""
    from .ids import parse_locus

    out: dict[str, str] = {}
    for f in paths:
        for e in read_jsonl(f):
            loc = (e.get("prov") or [{}])[0].get("locus")
            for x in (e["s"], e["t"]):
                if loc and (x not in out or parse_locus(loc).sort_key < parse_locus(out[x]).sort_key):
                    out[x] = loc
    return out


def apply_rejects(nodes: list[dict], m_edges: list[dict], rejected: set[tuple[str, str]],
                  keep_ids: set[str] | dict[str, str] = frozenset()) -> tuple[list[dict], list[dict]]:
    """Drop rejected (verse, node) tags; a node keeps its first *remaining* mention as provenance, and a node left
    with none disappears unless another layer uses it (keep_ids; a dict id → locus gives it that verse as
    provenance instead of the rejected tag)."""
    from .ids import parse_locus

    m_edges = [e for e in m_edges if (e["s"], e["t"]) not in rejected]
    by_node: dict[str, list] = defaultdict(list)
    for e in m_edges:
        by_node[e["t"]].append(e)
    out = []
    for n in nodes:
        es = sorted(by_node.get(n["id"], []), key=lambda e: parse_locus(e["s"]).sort_key)
        if not es and n["id"] not in keep_ids:
            continue
        if es:
            n["prov"] = [{"locus": es[0]["s"], "quote": es[0]["prov"][0]["quote"], "by": "new-text"}]
            n.setdefault("props", {})["mentions"] = len(es)
        elif isinstance(keep_ids, dict) and keep_ids.get(n["id"]):  # every tag rejected: the keeping edge's verse
            n["prov"] = [{"locus": keep_ids[n["id"]], "by": "new-text:kept-by-edge"}]
            n.setdefault("props", {})["mentions"] = 0
        out.append(n)
    return out, m_edges


# ------------------------------------------------------------------------------------------------ speakers
def speaker_turns(pid: str, corpus: str, verses: list[Verse], loci: list[tuple[str, str]], lex: dict,
                  known: dict[str, list[tuple[str, str]]]) -> tuple[list[dict], dict[str, str], list[dict], list[dict]]:
    """Speaker lines → turns. A turn runs from its speaker line to the next one, across chapter ends (the texts'
    own convention, as in the epics: a turn ends at the next uvāca line only; the return to narration is not marked;
    the first chapter's verses before any speaker line are narration). The speaker resolves to a figure when the undone-sandhi
    name is a hub form or a name the pack already knows (alias registry); otherwise it stays the text's word.
    → (segments, locus → speaker (id or label), speaker nodes to add, SPOKE edges)."""
    from .itihasa.tag import tok_norm
    from .translit import match_key

    segs, who_at, add_nodes, spoke = [], {}, {}, []
    cur = None  # (raw, resolved, start locus, unit)
    rows = list(zip(verses, (loc for loc, _ in loci)))
    # one display label per spelling-neutral name (a source's 'ṛṣīr uvāca' typo is still the ṛṣi)
    spell: dict[str, Counter] = defaultdict(Counter)
    for v in verses:
        if v.speaker_raw:
            spell[match_key(speaker_name(v.speaker_raw))][speaker_name(v.speaker_raw)] += 1
    display = {k: c.most_common(1)[0][0] for k, c in spell.items()}

    from .ids import parse_locus

    def in_scope(scope: str, loc: str) -> bool:
        if scope == "*":
            return True
        lo, hi = scope.split("..")
        return parse_locus(lo).sort_key <= parse_locus(loc).sort_key <= parse_locus(hi).sort_key

    def resolve(raw: str, loc: str) -> str | None:
        name = speaker_name(raw)
        for form in (name, name + "ḥ", name.rstrip("ḥ")):
            k = tok_norm(form)
            ids = {eid for scope, eid in known.get(k, []) if in_scope(scope, loc)}
            if len(ids) == 1:  # an agent's resolution for this stretch of the text (two candidates: left open)
                return next(iter(ids))
            hit = lex.get(k)
            if hit and hit[1] == "person":
                return f"{pid}:person/{hit[0].split('/', 1)[1]}"
        return None

    def close(last_loc: str) -> None:
        if cur:
            raw, rid, start, _ = cur
            segs.append({"id": f"seg:{pid}:{start.split(':')[1]}", "corpus": corpus, "from": start, "to": last_loc,
                         **({"speaker": rid} if rid else {}), "speaker_raw": raw})

    prev_loc = None
    for v, loc in rows:
        unit = v.path[:-1]
        if cur and v.speaker_raw:
            close(prev_loc)
            cur = None
        if v.speaker_raw:
            rid = resolve(v.speaker_raw, loc)
            cur = (v.speaker_raw, rid, loc, unit)
            if rid and rid not in add_nodes:
                hub = lex.get(tok_norm(speaker_name(v.speaker_raw)))
                add_nodes[rid] = {"id": rid, "kind": "person", "label": hub[2] if hub else speaker_name(v.speaker_raw),
                                  "basis": "text", "prov": [{"locus": loc, "by": "new-text"}],
                                  "props": {"layer": "structural", "discovered": "new-text:speaker",
                                            "speaker_raw": v.speaker_raw, **({"hub": hub[0]} if hub else {})}}
        if cur:
            raw, rid, _, _ = cur
            label = display.get(match_key(speaker_name(raw)), speaker_name(raw))
            who_at[loc] = rid or (label[:1].upper() + label[1:])
            if rid:
                spoke.append({"s": rid, "p": "SPOKE", "t": loc, "basis": "text", "status": "auto",
                              "prov": [{"locus": loc, "by": "new-text"}],
                              "props": {"layer": "structural", "method": "speaker-line", "speaker_raw": raw}})
        prev_loc = loc
    if prev_loc:
        close(prev_loc)
    return segs, who_at, list(add_nodes.values()), spoke


# ------------------------------------------------------------------------------------------------ command
def _read_source(src: str, slug: str, root: Path) -> tuple[bytes, str]:
    """→ (bytes, retrieved-from). URLs are downloaded into data/raw/<slug>/ (gitignored)."""
    raw_dir = root / "data/raw" / slug
    raw_dir.mkdir(parents=True, exist_ok=True)
    if re.match(r"^https?://", src):
        req = urllib.request.Request(src, headers={"User-Agent": "visvarupa-new-text"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        name = re.sub(r"[^A-Za-z0-9._-]", "_", src.rsplit("/", 1)[-1])[:80] or "source.txt"
        (raw_dir / name).write_bytes(data)
        return data, src
    p = Path(src)
    data = p.read_bytes()
    if p.resolve() != (raw_dir / p.name).resolve() and raw_dir not in p.resolve().parents:
        shutil.copyfile(p, raw_dir / p.name)
    return data, p.name


def _kind(src: str) -> str:
    s = src.lower()
    return "jsonl" if s.endswith(".jsonl") else "tsv" if s.endswith(".tsv") else "conllu" if s.endswith(".conllu") \
        else "text"


def _as_list(x: str | list[str] | None) -> list[str]:
    return [] if not x else [x] if isinstance(x, str) else list(x)


def split_prefix(src: str) -> tuple[tuple[int, ...], str]:
    """'10.25=page.wiki' → ((10, 25), 'page.wiki'): a page that holds one unit and numbers only its verses."""
    m = None if re.match(r"^https?://", src) else _PREFIXED.match(src)
    return (tuple(int(x) for x in m[1].split(".")), m[2]) if m else ((), src)


def apply_prefix(parsed: Parsed, prefix: tuple[int, ...]) -> None:
    """Give every verse of a one-unit page its full address: a short path is completed from the page's unit
    (॥ 7 ॥ on page 10.25 → 10.25.7); a full one must agree with it (else counted as `prefix_mismatch`)."""
    depth = len(prefix) + 1
    for v in parsed.verses:
        if len(v.path) < depth:
            v.path = prefix[:depth - len(v.path)] + v.path
        elif v.path[:len(prefix)] != prefix:
            parsed.stats["prefix_mismatch"] += 1
    parsed.names = {prefix if k in ((), (0,)) else (prefix[:depth - 1 - len(k)] + k if len(k) < depth - 1 else k): n
                    for k, n in parsed.names.items()}


def _refresh_clean(pack: Path, corpus: str) -> None:
    """--refresh: remove only what new-text generates (agent / hand-curated files are kept)."""
    for f in (pack / "corpus" / corpus).glob("*.jsonl") if (pack / "corpus" / corpus).exists() else []:
        f.unlink()
    for rel in ("nodes/hub-linked.jsonl", "nodes/speakers.jsonl", "edges/mentions.jsonl", "edges/speakers.jsonl"):
        (pack / rel).unlink(missing_ok=True)


def new_text(slug: str, title: str, pack_id: str | None = None, corpus: str | None = None,
             levels: list[str] | None = None, tradition: str = "", from_text: str | list[str] | None = None,
             licence: str = "", redistribute: bool = False, author: str | None = None,
             source_title: str | None = None, source_url: str | None = None, renumber: bool = False,
             gloss: str | list[str] | None = None, gloss_author: str | None = None, gloss_title: str | None = None,
             gloss_licence: str = "", gloss_url: str | None = None, refresh: bool = False,
             retag: bool = False) -> dict:
    if not SLUG_RE.match(slug):
        raise ValueError(f"slug must match {SLUG_RE.pattern}: {slug!r}")
    root = repo_root()
    pack = root / "packs" / slug
    ingest_p = pack / "ingest.json"
    if refresh and not pack_id and (pack / "manifest.json").exists():
        pack_id = read_json(pack / "manifest.json")["id"]
    pid = pack_id or re.sub(r"[^a-z0-9]", "", slug)[:10]
    if not ID_RE.match(pid):
        raise ValueError(f"pack id {pid!r} must match {ID_RE.pattern} (pass --id)")
    if not title and not (refresh and ingest_p.exists()):
        raise ValueError("--title is required for a new Sacred Text")
    if refresh and ingest_p.exists():  # `new-text <slug> --refresh` alone replays the recorded ingest
        rec = read_json(ingest_p)
        raw_dir = root / "data/raw" / slug

        def local(xs):  # recorded sources live in data/raw/<slug>/ (or are URLs, fetched again)
            out = []
            for x in xs:
                prefix, x = split_prefix(x)
                x = x if re.match(r"^https?://", x) else str(raw_dir / x)
                out.append(f"{'.'.join(map(str, prefix))}={x}" if prefix else x)
            return out

        from_text = from_text or local(rec.get("from_text", []))
        gloss = gloss or local(rec.get("gloss", []))
        renumber = renumber or rec.get("renumber", False)
        licence, redistribute = licence or rec.get("licence", ""), redistribute or rec.get("redistribute", False)
        author, source_title = author or rec.get("author"), source_title or rec.get("source_title")
        source_url, gloss_author = source_url or rec.get("source_url"), gloss_author or rec.get("gloss_author")
        gloss_title, gloss_url = gloss_title or rec.get("gloss_title"), gloss_url or rec.get("gloss_url")
        gloss_licence = gloss_licence or rec.get("gloss_licence", "")
        title = title if title and title != slug else rec.get("title", title)
    srcs = _as_list(from_text)
    parsed = Parsed([])
    shas, wheres, blobs = [], [], []
    for s in srcs:
        prefix, s = split_prefix(s)
        data, where = _read_source(s, slug, root)
        blobs.append(data)
        shas.append(hashlib.sha256(data).hexdigest())
        wheres.append(where)
        p = parse_source(data.decode("utf-8-sig"), _kind(s))
        if prefix:
            apply_prefix(p, prefix)
        parsed.verses += p.verses
        parsed.names.update(p.names)
        parsed.stats.update(p.stats)
    if srcs and not parsed.verses:
        raise ValueError("no verses found: mark each verse with a trailing ‘॥ 1.1 ॥’ / ‘// 1.1 //’, or use "
                         ".tsv/.jsonl/.conllu")
    renum = renumber_top(parsed) if renumber else {}
    if renum:
        for src_n, n in renum.items():  # the host work's chapter number stays visible in the unit name
            k = (n,)
            parsed.names[k] = (f"{parsed.names[k]} · " if parsed.names.get(k) else "") + f"source ch. {src_n}"
    if refresh and pack.exists():
        levels = levels or read_json(pack / "manifest.json")["corpora"][0]["levels"]
    if srcs:
        depth = max(len(v.path) for v in parsed.verses)
        levels = levels or DEFAULT_LEVELS.get(depth if depth > 1 else 2, DEFAULT_LEVELS[3])
    if refresh and pack.exists():
        man = read_json(pack / "manifest.json")
        if man["id"] != pid:
            raise ValueError(f"--refresh: packs/{slug} has id {man['id']!r}, not {pid!r}")
        corpus = man["corpora"][0]["id"]
        _refresh_clean(pack, corpus)
        res = {"refreshed": f"packs/{slug}", "id": pid, "corpus": corpus}
    else:
        res = new_pack(slug, pid, title, corpus, tradition, levels)
        corpus = res["corpus"]
    out = {**res, "verses": 0, "units": 0, "hub_nodes": 0, "mentions": 0, "passages": 0}
    if not srcs:
        return out
    # a one-level source under two levels: the spine prefixes unit 1 (build_spine) – keep Verse paths in step
    if len(levels) == 2:
        for v in parsed.verses:
            if len(v.path) == 1:
                v.path = (1, *v.path)
    spine, loci = build_spine(corpus, levels, [(v.path, v.text) for v in parsed.verses], parsed.names)
    write_json(pack / "corpus" / f"{corpus}.structure.json", spine)
    man = read_json(pack / "manifest.json")
    sid = f"src:{slugify(slug)}-text"
    sha = shas[0] if len(shas) == 1 else hashlib.sha256(b"".join(blobs)).hexdigest()
    where_note = wheres[0] if len(wheres) == 1 else "; ".join(f"{w} (sha256 {h[:16]}…)" for w, h in zip(wheres, shas))
    prev_src = {s["id"]: s for s in man.get("sources", [])}
    keep = [s for s in man.get("sources", []) if GEN_NOTE not in (s.get("notes") or "")]
    prim = {k: v for k, v in {
        "id": sid, "role": "primary-text", "lang": "sa", "title": source_title or f"{title} (Sanskrit)",
        "url": source_url or (wheres[0] if wheres[0].startswith("http") else None),
        "licence": licence or "unknown – confirm before redistributing (kept local until then)",
        "redistribute": bool(redistribute and licence), "sha256": sha, "author": author,
        "retrieved": dt.date.today().isoformat(),
        "notes": f"{GEN_NOTE} from {where_note}" + (" (sha256 of the pages concatenated in order)" if len(shas) > 1
                                                     else "") + "; Devanāgarī/IAST by deterministic transliteration",
    }.items() if v is not None}
    same = prev_src.get(sid, {})
    if same.get("sha256") == sha and same.get("retrieved"):  # unchanged bytes: keep the date (byte-stable refresh)
        prim["retrieved"] = same["retrieved"]
    man["sources"] = [prim] + keep
    man["corpora"][0]["sources"] = [sid] + [s for s in man["corpora"][0].get("sources", []) if s != sid
                                            and any(k["id"] == s for k in keep)]
    man["corpora"][0]["edition"] = source_title or man["corpora"][0]["edition"]
    ships = bool(redistribute and licence)
    # ---- speakers (deterministic) ------------------------------------------------------------------------------
    lex = hub_lexicon(root)
    # a re-ingest does not widen the tagging: hubs formed since (often from this very pack's extraction) would add
    # tags no agent has verified. `--retag` widens it on purpose (then re-verify: queue build <slug>)
    frozen = set(read_json(ingest_p).get("lexicon_hubs", [])) if refresh and ingest_p.exists() and not retag else set()
    if frozen:
        lex = {f: v for f, v in lex.items() if v[0] in frozen}
    from .itihasa.tag import tok_norm

    known: dict[str, list[tuple[str, str]]] = defaultdict(list)  # name → [(scope 'from..to' or '*', entity)]
    regp = pack / "alias_registry.json"
    old_reg = read_json(regp)["entities"] if regp.exists() else []
    for e in old_reg:  # speaker names the pack has already resolved (alias t=speaker, scoped, written by promote)
        for a in e.get("aliases", []):
            if a.get("t") == "speaker" and not a.get("ambiguous"):
                known[tok_norm(a["a"])].append((a.get("scope") or "*", e["id"]))
    segs, who_at, spk_nodes, spoke = speaker_turns(pid, corpus, parsed.verses, loci, lex, known)
    # ---- gloss (public-domain Indian English, aligned by the Sanskrit it reprints) ------------------------------
    en_at: dict[str, dict] = {}
    gstats: Counter = Counter()
    gsrcs = _as_list(gloss)
    if gsrcs:
        items, gshas, gwheres, gblobs = [], [], [], []
        for g in gsrcs:
            data, where = _read_source(g, slug, root)
            gblobs.append(data)
            gshas.append(hashlib.sha256(data).hexdigest())
            gwheres.append(where)
            items += parse_gloss(data.decode("utf-8-sig"))
        en_at, gstats = align_gloss(items, loci)
        gid = f"src:{slugify(slug)}-gloss-en"
        gsha = gshas[0] if len(gshas) == 1 else hashlib.sha256(b"".join(gblobs)).hexdigest()
        gprev = prev_src.get(gid, {})
        man["sources"].append({k: v for k, v in {
            "id": gid, "role": "gloss", "lang": "en", "title": gloss_title or f"{title} (English)",
            "url": gloss_url or (gwheres[0] if gwheres[0].startswith("http") else None),
            "licence": gloss_licence or "unknown", "redistribute": bool(gloss_licence),
            "sha256": gsha, "author": gloss_author,
            "retrieved": gprev["retrieved"] if gprev.get("sha256") == gsha and gprev.get("retrieved")
            else dt.date.today().isoformat(),
            "notes": f"{GEN_NOTE} (gloss) from " + "; ".join(f"{w} (sha256 {h[:16]}…)" for w, h in zip(gwheres, gshas))
                     + f"; {gstats['aligned']} items aligned to verses by their reprinted Sanskrit",
        }.items() if v is not None})
        man["corpora"][0]["sources"].append(gid)
    gloss_ships = bool(gsrcs and gloss_licence)
    if ships:
        man["corpora"][0]["passages"] = f"corpus/{corpus}"
        by_book: dict[str, list] = defaultdict(list)
        sraw = {loc: v.speaker_raw for v, (loc, _) in zip(parsed.verses, loci)}
        for loc, t in loci:
            rec = {"locus": loc, "sa": t, "dev": iast_to_dev(t), "quality": {"dev": "translit"}}
            if who_at.get(loc):
                rec["speaker"] = who_at[loc]
            if sraw.get(loc):
                rec["props"] = {"speaker_raw": sraw[loc]}
            if gloss_ships and loc in en_at:
                rec["en"] = en_at[loc]["en"]
                rec["gloss"] = {"src": f"src:{slugify(slug)}-gloss-en", "refs": en_at[loc]["refs"],
                                "align": en_at[loc]["score"]}
            by_book[loc.split(":")[1].split(".")[0]].append(rec)
        for b, recs in by_book.items():
            write_jsonl(pack / "corpus" / corpus / f"{b}.jsonl", recs)
        out["passages"] = len(loci)
    elif gloss_ships and en_at:  # Sanskrit stays local: the English ships on its own, one section per unit
        by_unit: dict[str, list] = defaultdict(list)
        for loc, _ in loci:
            if loc in en_at:
                by_unit[loc.split(":")[1].rsplit(".", 1)[0]].append(f"{loc.split(':')[1]}  {en_at[loc]['en']}")
        recs = [{"ref": u, "sarga": u, "src": f"src:{slugify(slug)}-gloss-en", "quality": "aligned",
                 "text": "\n".join(lines)} for u, lines in by_unit.items()]
        write_jsonl(pack / "gloss" / "en" / "1.jsonl", recs)
    # a local cache of the parsed verses (gitignored): queue build reads it when the passages are not committed
    write_jsonl(root / "data/raw" / slug / "verses.parsed.jsonl",
                [{"locus": loc, "sa": t, **({"speaker": who_at[loc]} if who_at.get(loc) else {})} for loc, t in loci])
    # ---- hub tagging -------------------------------------------------------------------------------------------
    nodes, m_edges, reg = tag_hubs(pid, loci, lex)
    lexicon_hubs = sorted(frozen or {n["props"]["hub"] for n in nodes + spk_nodes if n["props"].get("hub")})
    # entities and SPOKE edges another layer already owns (agents' extracted-*, curated-*): a re-ingest tags into
    # them instead of defining them twice
    owned_nodes = {n["id"]: n for f in (pack / "nodes").glob("*.jsonl") if f.name not in ("hub-linked.jsonl",
                   "speakers.jsonl") for n in read_jsonl(f)} if (pack / "nodes").exists() else {}
    owned_edges = {(e["s"], e["p"], e["t"]) for f in (pack / "edges").glob("*.jsonl")
                   if f.name not in ("mentions.jsonl", "speakers.jsonl") for e in read_jsonl(f)} \
        if (pack / "edges").exists() else set()
    owned_spoke = {(s, t) for s, p, t in owned_edges if p == "SPOKE"}
    nodes = [n for n in nodes if n["id"] not in owned_nodes]  # their tags (MENTIONS) still point at them
    m_edges = [e for e in m_edges if (e["s"], e["p"], e["t"]) not in owned_edges]
    spoke = [e for e in spoke if (e["s"], e["t"]) not in owned_spoke and e["s"].split(":", 1)[1].startswith("person/")]
    spk_nodes = [n for n in spk_nodes if n["id"] not in owned_nodes and n["id"].split(":", 1)[1].startswith("person/")]
    rp = pack / "rejected_tags.json"
    if rp.exists():  # tags an extraction agent rejected stay rejected on every re-ingest
        rej = {(r["locus"], r["node"]) for r in read_json(rp)["items"]}
        keep = edge_loci((pack / "edges").glob("extracted-*.jsonl"))
        nodes, m_edges = apply_rejects(nodes, m_edges, rej, keep)
        alive = {n["id"] for n in nodes}
        reg = [e for e in reg if e["id"] in alive]
        out["rejected_tags_applied"] = len(rej)
    have = {n["id"] for n in nodes}
    for n in spk_nodes:
        if n["id"] in have:  # already tagged from a verse: keep that quoted provenance, note the speaker role
            next(x for x in nodes if x["id"] == n["id"])["props"]["speaker_raw"] = n["props"]["speaker_raw"]
    spk_only = [n for n in spk_nodes if n["id"] not in have]
    if nodes:
        write_jsonl(pack / "nodes" / "hub-linked.jsonl", nodes, sort_key="id")
        write_jsonl(pack / "edges" / "mentions.jsonl", m_edges)
    if spk_only:
        write_jsonl(pack / "nodes" / "speakers.jsonl", spk_only, sort_key="id")
    if spoke:
        write_jsonl(pack / "edges" / "speakers.jsonl", spoke)
    reg += [{"id": n["id"], "label": n["label"], "kind": n["kind"], "aliases": []} for n in spk_only]
    new_by_id = {e["id"]: e for e in reg}
    for e in old_reg:  # entries written by later passes (promote: the pack's own figures, speaker names) survive
        if e["id"] in new_by_id:
            have_a = {a["a"] for a in new_by_id[e["id"]]["aliases"]}
            new_by_id[e["id"]]["aliases"] += [a for a in e.get("aliases", []) if a.get("t") != "inflected"
                                              and a["a"] not in have_a]
        else:
            new_by_id[e["id"]] = e
    for e in new_by_id.values():  # an entry's kind is its id's kind (repairs any entry an earlier run got wrong)
        e["kind"] = e["id"].split(":", 1)[1].split("/", 1)[0]
    write_json(regp, {"contract": "visvarupa.aliases/1", "entities": sorted(new_by_id.values(), key=lambda e: e["id"])})
    if segs:
        write_jsonl(pack / "segments.jsonl", segs, sort_key="id")
    man["coverage"] = {"layers": ["L1 spine", "L2 hub-linked figures and ideas (new-text lexicon)"]
                       + (["L2 speaker turns (deterministic)"] if segs else [])
                       + (["PD English gloss (aligned by Sanskrit)"] if en_at else []),
                       "pending": "the text's own figures, relations and teachings (visvarupa queue build "
                                  f"{slug})"}
    write_json(pack / "manifest.json", man)
    # the ingest itself, so `new-text <slug> --refresh` replays it exactly (local sources by their path under
    # data/raw/<slug>/, where _read_source keeps a copy of every source)
    raw_dir = (root / "data/raw" / slug).resolve()

    def rel(xs: list[str]) -> list[str]:
        out = []
        for x in xs:
            prefix, x = split_prefix(x)
            tag = f"{'.'.join(map(str, prefix))}=" if prefix else ""
            if re.match(r"^https?://", x):
                out.append(tag + x)
                continue
            p = Path(x).resolve()
            out.append(tag + (p.relative_to(raw_dir).as_posix() if raw_dir in p.parents else p.name))
        return out

    write_json(ingest_p, {k: v for k, v in {
        "note": "recorded by visvarupa new-text; `uv run visvarupa new-text <slug> --refresh` replays it. Local "
                f"sources are read from data/raw/{slug}/ (gitignored): fetch them again from source_url if missing.",
        "title": title, "from_text": rel(srcs), "levels": levels, "renumber": renumber or None, "licence": licence,
        "redistribute": redistribute, "author": author, "source_title": source_title, "source_url": source_url,
        "gloss": rel(gsrcs) or None, "gloss_author": gloss_author, "gloss_title": gloss_title,
        "gloss_licence": gloss_licence or None, "gloss_url": gloss_url,
        "lexicon_hubs": lexicon_hubs}.items() if v not in (None, "", [])})
    st = dict(parsed.stats)
    out.update({"verses": len(loci), "units": len(spine["units"]), "hub_nodes": len(nodes), "mentions": len(m_edges),
                "speaker_turns": len(segs), "speakers_resolved": sum(1 for s in segs if s.get("speaker")),
                "gloss": dict(gstats) if gsrcs else None, "parse": st,
                "renumbered": {str(k): v for k, v in renum.items()} if renum else None,
                "levels": levels, "sha256": sha, "redistribute": man["sources"][0]["redistribute"],
                "next": [f"uv run visvarupa validate packs/{slug}", "uv run visvarupa build-bridges",
                         f"uv run visvarupa queue build {slug}", "uv run visvarupa validate bridges",
                         "uv run visvarupa compile"]})
    return {k: v for k, v in out.items() if v is not None}


def _unused() -> None:  # keep imports referenced for linters in minimal builds
    _ = read_jsonl
