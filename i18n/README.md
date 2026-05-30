# i18n — 5etools translation pipeline

Multilingual translation infrastructure for [5etools](https://github.com/5etools-mirror-3/5etools-src). All design rationale lives in [`SPEC.md`](./SPEC.md).

## Quickstart

```bash
# One-time setup (from repo root)
cd i18n && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && cd ..

# 1. Generate English glossary source files (once, or after upstream update)
#    Writes i18n/en/glossary/*.json with source-book locations per entry
i18n/.venv/bin/python scripts/seed_glossary_en.py

# 2. Pre-fill target-language glossary with LLM (run before translating)
i18n/.venv/bin/python scripts/prefill_glossary.py --lang fr --dry-run   # preview
i18n/.venv/bin/python scripts/prefill_glossary.py --lang fr             # fill

# 3. Audit and correct LLM-generated glossary entries
i18n/.venv/bin/python scripts/audit_glossary.py --lang fr --by-source

# 4. (Optional) Export glossaries to PO for Weblate review
i18n/.venv/bin/python scripts/weblate/to_po.py --lang fr
#    → writes i18n/_po/fr/*.po (git-ignored, ephemeral)
#    Import those files into Weblate, let reviewers approve/edit entries,
#    then export from Weblate and pull the result back:
i18n/.venv/bin/python scripts/weblate/from_po.py --lang fr --dry-run  # preview
i18n/.venv/bin/python scripts/weblate/from_po.py --lang fr             # apply

# 5. Translate a file (dry-run: no API calls, validates pipeline end-to-end)
i18n/.venv/bin/python scripts/translate.py --source data/class/class-cleric.json --lang fr --dry-run

# 6. Real run (requires Ollama running locally with your model)
i18n/.venv/bin/python scripts/translate.py --source data/class/class-cleric.json --lang fr
```

Output lands at `i18n/<lang>/data/<source>` — for example
`i18n/fr/data/class/class-cleric.json`. A translation cache is maintained at
`i18n/<lang>/_cache/translations.json` to avoid redundant LLM calls across runs.

## Layout

```text
i18n/
├── SPEC.md              # design doc — read first
├── DEPLOY.md            # build + deploy guide
├── config/
│   ├── config.yaml      # backend + runtime knobs
│   └── tag-policy.yaml  # per-tag rules (heavily commented)
├── en/                  # English glossary source files (git-ignored, auto-generated)
│   └── glossary/        # one .json per category, entries include "locations"
├── _po/                 # ephemeral PO exports for Weblate (git-ignored)
│   └── <lang>/          # one .po per category, regenerate with to_po.py
└── <lang>/              # e.g. fr/
    ├── glossary/        # curated translations (source: human | llm)
    ├── data/            # translated mirror of upstream data/
    └── _cache/
        └── translations.json  # persistent fragment-level translation cache
```

## Browser-side glossary bundles

The runtime renderer plugin (`js/render-i18n.js`) reads two browser globals
that are *derived* from the curated glossary + tag policy. They live in
`i18n/web/` and are **gitignored** — regenerate them whenever you edit a
glossary file:

```bash
i18n/.venv/bin/python scripts/build_renderer_assets.py             # all langs
i18n/.venv/bin/python scripts/build_renderer_assets.py --lang fr   # one lang
```

Output: `i18n/web/glossary-<lang>.js` (~25 KB gzipped) and
`i18n/web/tag-glossary-map.js` (~1 KB). The single source of truth is
`i18n/<lang>/glossary/*.json` + `config/tag-policy.yaml`.

## Scripts (repo root)

The pipeline scripts live at `scripts/` in the repo root (alongside `5etools-src/` and `i18n/`):

```text
scripts/
├── translate.py              # main orchestration
├── segments.py               # encode / compose segment trees
├── glossary.py               # glossary loader + lookup
├── backends.py               # Stub / Ollama / Anthropic
├── paths.py                  # shared path constants
├── seed_glossary_en.py       # generate i18n/en/glossary/ with source-book locations
├── prefill_glossary.py       # LLM-fill missing glossary entries per category
├── srd_glossary_extract.py   # align official SRD PDFs → EN/target term mappings
├── insert_translation_from_csv.py  # fill glossary from a 2-col source,target CSV
├── audit_glossary.py         # review queue for source:"llm" entries
├── build_renderer_assets.py  # bundle glossary into browser JS
├── build_site.py             # full dist/ builder
└── weblate/
    ├── to_po.py              # JSON → Gettext PO for Weblate import
    └── from_po.py            # PO → JSON merge after Weblate review
```

The venv and `requirements.txt` remain in `i18n/` — run scripts with `i18n/.venv/bin/python scripts/<name>.py`.

## Aligning with the official SRD

`scripts/srd_glossary_extract.py` derives **EN → target-language** term mappings
straight from the two official SRD 5.2.1 PDFs (English + a translation), so
glossary entries can be corrected against the authoritative published wording.
Drop both PDFs in `i18n/officials_sources/`.

The **English side** can come from either the EN SRD PDF (`--en`) or — preferred —
the structured 5etools JSON (`--en-data`). The target language always comes from
its translated PDF (`--target`).

```bash
# RECOMMENDED: English fingerprints from the 5etools data, French from the PDF.
# Pass the source book(s) the target maps to (XPHB spells + XMM creatures for
# the SRD). Preview first with --dry-run:
i18n/.venv/bin/python scripts/srd_glossary_extract.py \
  --en-data --en-source XPHB XMM \
  --target i18n/officials_sources/srd_cc_v5.2.1_fr.pdf \
  --lang fr --apply --add-missing --dry-run

# Drop --dry-run to write. Corrections never touch source:"human"; every entry
# the script creates or corrects is stamped source:"script" + --model.

# Alternative: parse the English SRD PDF instead of the data (no submodule needed):
i18n/.venv/bin/python scripts/srd_glossary_extract.py \
  --en i18n/officials_sources/srd_cc_v5.2.1_en.pdf \
  --target i18n/officials_sources/srd_cc_v5.2.1_fr.pdf \
  --lang fr --out /tmp/srd_fr_map.json
```

**Why `--en-data` is preferred:** the EN PDF prints SRD *display* names
(`Acid Arrow`, curly apostrophes), but 5etools tags key on the canonical names
(`Melf's Acid Arrow`, straight apostrophes). Using the JSON as the English side
makes every match land on the exact glossary/tag key, with no PDF-parsing
fragility and the full corpus available. Scope to the book whose stats match the
target with `--en-source` — pass one book code per source, e.g. `--en-source XMM`
to translate the Monster Manual (creatures) or `--en-source XPHB` for the PHB
(spells, the default). To cover the whole SRD (PHB spells + MM creatures) pass
both: `--en-source XPHB XMM`. Loading *all* books instead would mix 2014/2024
stat lines and cause wrong-edition collisions.

The PDFs are *parallel monolingual* documents (each sorted in its own
alphabetical order), so they're aligned with language-independent signals:

- **Spells** — fully automatic. Fingerprint = level + school + caster classes +
  V/S/M components + concentration + range (normalised to metres), with a
  cognate tiebreak for collisions. **339/339 FR spells align, no manual input.**
- **Creatures** — fully automatic. Fingerprint = CR + AC + HP + HP-dice +
  the six ability scores (all language-independent numbers); the name is read
  from the running-header/title above each stat block. **332/332 FR creatures
  align.** Stat-block labels are matched from a list of variants per language
  (the profile's `ac_labels`/`hp_labels`/`cr_labels`), so both the abbreviated
  SRD form (`CA`/`Pv`/`FP`) and full-word book forms
  (`Classe d'armure`/`Points de vie`/`Puissance`/`Dangerosité`) parse; ability
  scores are read whether the value is on the label line or the next one.
  Extracted target names are sanitised — ALL-CAPS headings are folded to French
  sentence case, and prose/page-number/OCR-junk headings are dropped so a noisy
  scan can't write garbage on `--apply`.

  Caveat: this needs a digitally-typeset PDF with a clean text layer. A
  *scanned* book with an OCR text layer corrupts the very digits the fingerprint
  relies on (e.g. `18`→`78`, `18d10`→`18dl O`), so many stat blocks won't parse
  or match. A clean web/PDF export (e.g. aidedd) works; an OCR'd scan does not.
- **Typed rules-glossary** (`[Condition]` / `[Action]` / `[Area of Effect]` /
  `[Hazard]` / `[Attitude]`) — extracted by type, then paired via per-language
  `overrides` + difflib cognate similarity. Low-confidence pairs are printed as
  a **review queue** rather than guessed silently.

**Flags:** `--en-data` builds the English side from 5etools JSON (canonical
keys; scope with `--en-source <BOOK...>`);
`--add-missing` inserts SRD terms absent from the glossary (as `source:"script"`);
`--dry-run` previews `--apply` without writing; `--no-creatures` skips the slower
stat-block pass.

Per-book example — translate the Monster Manual against a French MM PDF:

```bash
i18n/.venv/bin/python scripts/srd_glossary_extract.py \
  --en-data --en-source XMM \
  --target path/to/manuel_des_monstres_fr.pdf \
  --lang fr --apply --add-missing --dry-run
```

Adding a language = filling one `LangProfile` dataclass in the script (localized
school/class names, the spell level-line regex, stat-block field labels incl.
AC/HP/CR + ability abbreviations, range tokens, bracket-label → type map). The
`FR` profile is the worked, validated example. Requires `pymupdf` (in
`requirements.txt`).

### Inserting translations from a CSV

When you already have a clean term table, `scripts/insert_translation_from_csv.py`
is simpler and more reliable than any PDF/SRD alignment. Give it a CSV with a
**source-language** column (English — the glossary key) and a **target-language**
column (the translation). It scans every `i18n/<lang>/glossary/*.json`, matches
each entry's English key against the CSV (exact, then case-insensitive with
smart-quote/whitespace normalisation), and fills in or corrects the translation.
A curated CSV is authoritative, so writes are stamped `source:"human"` (trusted).
An existing `source:"human"` entry with a *different* translation is left alone
unless `--overwrite-human`. It previews by default; pass `--apply` to write.

```bash
# Preview (no writes); also list 20 CSV rows that matched no glossary key:
i18n/.venv/bin/python scripts/insert_translation_from_csv.py \
  --csv terms_fr.csv --lang fr --show-unmatched 20

# Header row + named columns + semicolon delimiter, then write:
i18n/.venv/bin/python scripts/insert_translation_from_csv.py \
  --csv terms.csv --lang fr --has-header \
  --source-col English --target-col "Français" --delimiter ';' --apply
```

Columns default to index `0` (source) and `1` (target); the delimiter is
auto-sniffed (`,` `;` tab `|`) when not given.

## Switching backends

Edit `config/config.yml`:

```yaml
translator:
  backend: ollama          # stub | ollama | anthropic
  model: gemma3:27b        # for ollama
```

For Anthropic, also `export ANTHROPIC_API_KEY=...`.

## Weblate integration (CI)

Two GitHub Actions workflows manage the PO round-trip automatically:

| Workflow | Trigger | What it does |
|---|---|---|
| `weblate-export.yml` | Push to `main` when `i18n/*/glossary/**/*.json` changes | Runs `seed_glossary_en.py` + `to_po.py`, force-pushes PO files to the `weblate` branch |
| `weblate-import.yml` | Manual (`workflow_dispatch`) | Reads PO from the `weblate` branch, runs `from_po.py`, opens a PR to `main` with JSON updates |

**Flow:**

```
main (JSON changes)
  └─ weblate-export.yml ──► weblate branch (PO files)
                                    │
                            Weblate reads & translators approve
                                    │
                            weblate-import.yml (manual)
                                    │
                             PR → main (JSON updated)
```

**Weblate setup (one-time):**
1. Add this repo, select `weblate` as the VCS branch
2. File mask: `i18n/_po/<lang>/*.po`
3. Source language: `en` (bilingual PO — no separate template)
4. Allow Weblate to commit directly to the `weblate` branch

The `langs` input on `weblate-export.yml` defaults to `fr`; pass `fr,de` etc. for multiple languages.

## Deploying the site

See [`DEPLOY.md`](./DEPLOY.md) for the full build + deploy guide (local serve,
Docker, and Cloudflare Pages CI).

## Status

v3 — pipeline functional end-to-end with Ollama (MLX models on Apple Silicon validated). Flat leaf payload, fragment-level cache, category-aware glossary pre-fill, source-book locations in EN glossary, Gettext PO export/import for Weblate. See [`SPEC.md` §9](./SPEC.md#9-current-state-as-of-v2) for the full status and TODO list.
