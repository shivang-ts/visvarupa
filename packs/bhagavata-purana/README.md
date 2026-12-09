# Bhāgavata Purāṇa

> **Thesis:** Kṛṣṇa's life told as devotion: the Bhāgavata frames every līlā – the butter thief, Kāliya, Govardhana,
> Sudāmā – as the Lord drawing beings to himself, and the graph ties each to the verse that tells it.

Tradition Pack `bhag` (folder `packs/bhagavata-purana/`, corpus `bhp`, loci `bhp:<skandha>.<adhyāya>.<śloka>`, e.g.
`bhp:10.25.19`, Kṛṣṇa lifting Govardhana).

## Scope

- **Text:** Śrīmadbhāgavatapurāṇam from Sanskrit Wikisource, one page per adhyāya, each pinned by revision id
  (CC BY-SA 4.0 transcription of a public-domain text; passages ship). **205 of the 335 adhyāyas (7,974 verses)**,
  including 59 of skandha 10's 90. The rest are withheld until their pages are repaired (see below).
- **Which chapters ship is decided by code** (`pipeline/scripts/bhagavata_pages.py select`): the page's verses must
  number 1…N with no gap, repeat or stray text, and every verse must read like GRETIL's verse at the same address
  (GRETIL's e-text is CC BY-NC-SA 4.0: used locally as a reference only, never committed). Edition variants pass;
  shifted numbering, a verse from elsewhere or an editor's note inside a verse do not.
- **English:** none yet. No public-domain Indian translation is available as text (M.N. Dutt's 1895 prose translation
  is not digitised; Chatterjee's 1895 volume is page images of the first skandhas). Study renderings
  (`visvarupa gloss`) are the route.
- **Graph so far:** the figures and ideas the Bhāgavata shares with the canon (Kṛṣṇa, Viṣṇu, Brahmā, Śiva, Dharma,
  Ātman, Māyā …), each verse that names them, and 693 speaker turns (Śuka, Maitreya, the Lord, Sūta, the king,
  Vidura, Nārada …).
- **Bridges:** 264 shared hubs tie it to all nine other Sacred Texts, most of all to the Mahābhārata and the
  Rāmāyaṇa; Kṛṣṇa (`canon:person/krishna`) now spans the Gītā, the Mahābhārata and the Bhāgavata.

## Known gaps

- 130 adhyāyas withheld, each with its reason in `TODO_REPAIR.json` (most: a dropped, shifted or repeated verse
  number on the Wikisource page; a few: an inserted passage or an editor's Marathi note inside a verse).
- The Bhāgavata's own figures, places and events (Yaśodā, Nanda, Kāliya, Govardhana, Sudāmā, the gopīs …) come
  from the extraction queue, not yet run: `visvarupa queue build bhagavata-purana`, skandha 10 first.
- No English (above). No commentary (Śrīdhara's would be a separate pack with COMMENTS_ON links).

## How it was built

```bash
python pipeline/scripts/bhagavata_pages.py fetch      # pages → data/raw/bhagavata-purana/ (+ FETCH.json, sha256)
# optional, for verification: GRETIL's plain text → data/raw/bhagavata-purana/gretil/sa_bhAgavatapurANa.txt
python pipeline/scripts/bhagavata_pages.py select     # → pages.txt, SELECT.json, TODO_REPAIR.json
uv run visvarupa new-text bhagavata-purana --refresh  # replays ingest.json (the pages.txt list, 'skandha.adhyāya=page')
uv run visvarupa build-bridges && uv run visvarupa validate packs/bhagavata-purana bridges
```

Each page is passed as `<skandha>.<adhyāya>=<file>`: the page is the chapter, and its verse marks carry only the
verse number. The parser repairs a mark whose number the page dropped (`॥ ॥` → the previous verse plus one), reads
dashed and single-daṇḍa speaker lines, drops metre labels and the editor's chapter summaries, and never takes a
numbered colophon for a verse (`tests/test_purana_pages.py`).
