# 5etools Translation Pipeline — Project Spec

**Status**: v2 — pipeline validated end-to-end with real local models (mistral-small:24b, qwen3:32b, gemma3:27b). All core quality and robustness work is done; focus now shifts to coverage, glossary completeness, and CI.
**Target language for v1**: French (FR). Architecture supports DE, ES, PT later.

---

## 1. Goal

Build an automated pipeline that translates the [5etools](https://github.com/5etools-mirror-3/5etools-src) D&D dataset into multiple languages. The pipeline must:

- Detect new or modified entries in upstream 5etools and translate only what changed.
- Preserve all 5etools `{@tag ...}` inline tags exactly so hyperlinks keep working.
- Maintain a per-language glossary as the single source of truth for D&D term translations.
- Support surgical re-translation when the glossary is corrected.
- Run the initial bulk translation via Anthropic (~$20 one-time), then maintain via local Ollama for free.
- Localized display achieved via a small **renderer-fork plugin** rather than a heavy renderer rewrite.

## 2. Scope

**In scope (v1):**

- Translating all player-facing prose under `data/**`: `class/`, `spells/`,
  `bestiary/`, `book/`, `adventure/`, plus the flat files (`items.json`,
  `feats.json`, `backgrounds.json`, `actions.json`, etc.).
- Tag-aware translator with per-tag policy and structural validation.
- Glossary loader with case-insensitive lookup and gap reporting.
- Backends: stub (offline testing), Ollama (local), Anthropic (cloud).
  Both real backends are interchangeable for both the initial bulk run and
  subsequent incremental updates — the choice is a runtime config knob.
- **Pre-flight unknown-tag scan**: before translating anything, the pipeline
  walks every source file, collects every `{@tag}` name in use, and halts
  with a report if any tag is missing from `config/tag-policy.yaml`.
  Translation proceeds only when the policy covers 100% of observed tags.

**Out of scope (v1):**

- The renderer fork itself (separate workstream — see §8).
- GitHub Actions CI mode and automatic PR creation (later iteration).

**Deferred decisions** (see §9 TODO):

- Whether to translate `data/generated/**` and any `foundry-*.json` files
  (auto-regenerated and/or VTT-only — decision parked).

## 3. Repo layout

`5etools-src/` is a **git submodule** pointing at the upstream mirror. All translation work lives under `i18n/` and `scripts/` at the repo root.

```text
.
├── 5etools-src/                           # upstream 5etools — git submodule (DO NOT EDIT)
│   └── data/                              # English source data, read-only
├── js/
│   └── render-i18n.js                     # our only JS addition — renderer localisation plugin
├── scripts/                               # translation pipeline (Python)
│   ├── translate.py                       # main entry point
│   ├── segments.py                        # segment encode/compose/validate
│   ├── tag_parser.py                      # lexer + pipe-splitter + policy loader
│   ├── glossary.py                        # object-schema loader + reverse index
│   ├── backends.py                        # stub | ollama | anthropic
│   ├── paths.py                           # shared path constants
│   ├── preflight.py                       # unknown-tag pre-flight (hard fail)
│   ├── audit_glossary.py                  # canonical diff + --by-source review queue
│   ├── prefill_glossary.py                # LLM-fill missing glossary entries
│   ├── seed_glossary_en.py                # generate i18n/en/glossary/ from upstream data/
│   ├── build_renderer_assets.py           # bundle glossary + tag-map for browser
│   ├── inject_renderer.py                 # patch 5etools HTML to load render-i18n.js
│   ├── compare_models.py                  # multi-model A/B harness (dev tool)
│   └── weblate/
│       ├── to_po.py                       # JSON glossaries → Gettext PO for Weblate import
│       └── from_po.py                     # pull Weblate-reviewed PO back into JSON
├── i18n/
│   ├── SPEC.md                            # THIS FILE
│   ├── README.md                          # how to run the pipeline
│   ├── DEPLOY.md                          # build + deploy guide
│   ├── requirements.txt                   # PyYAML, requests, anthropic (optional)
│   ├── config/
│   │   ├── config.yml                     # backend choice, batch size, retries
│   │   └── tag-policy.yaml                # per-tag categorization (long & well-commented)
│   ├── en/                                # English source glossaries (git-ignored, generated)
│   │   └── glossary/                      # ~10 k entries with source book locations
│   ├── _po/                               # ephemeral PO exports (git-ignored)
│   │   └── <lang>/                        # one .po per category per language
│   └── <lang>/                            # e.g. fr/
│       ├── glossary/                      # curated translations (source: human | llm)
│       │   ├── spells.json
│       │   ├── creatures.json
│       │   ├── items.json
│       │   ├── … (one file per tag category)
│       │   └── adventures/<id>/{creatures,places,proper_nouns}.json
│       ├── data/                          # translated mirror of 5etools-src/data/
│       ├── _cache/
│       │   └── translations.json          # fragment-level translation cache
│       └── locale/                        # (planned) ribbons + parser tables
└── .venv/                                 # python venv (not committed)
```

## 4. Core design decisions

### 4.1 — Single-fork strategy (vs. side-by-side repos)

Per-language repo (the original spec's `5etools-fr/`) is replaced by **one fork of 5etools-src containing all languages under `i18n/`**. Reasons:

- The renderer fork lives natively in the same repo and can read both upstream English data and per-language i18n data.
- Single deployable artifact for any self-hosted instance.
- Upstream sync is one git remote, not N.
- New languages are subdirectories under `i18n/`, not new repos.

### 4.2 — Translation Strategy 1 (purist) with slot-2 inflection

5etools tags like `{@spell Fireball|PHB}` use the English `name` slot as a URL/lookup key. We never modify it. Two pipe-separated slots are sacred (`name`, `source`); the third (`displayText`) is prose.

**Resolution path:**

1. If the tag already has a `displayText` (slot 2), translate it as prose.
2. Else, the renderer-fork plugin looks up `name` in the glossary at render time and shows the localized form.
3. If French grammar requires an inflection the glossary's lemma can't satisfy (plural, capitalization, contracted article), the agent **injects** a slot-2 displayText. This is morphological, not a different translation.

Property: glossary corrections are surgical. Only entries with agent-injected slot 2 need re-translation; the rest pick up the new glossary form for free at render time.

### 4.3 — Tag policy as data, not code

Every 5etools tag is classified into one of four categories in `config/tag-policy.yaml`:

| Category | Examples | Action |
|---|---|---|
| **A** Formatting wrapper | `@b`, `@i`, `@note`, `@tip`, `@footnote`, `@homebrew` | Translate inner prose (recurse on nested tags) |
| **B** Mechanical / ribbon | `@dice`, `@damage`, `@hit`, `@dc`, `@actSave`, `@h`, `@m` | NEVER modify. English ribbon strings are localized in the renderer fork, not in data |
| **C** Content link | `@spell`, `@item`, `@creature`, `@feat`, `@class`, `@condition`, ... | Translate slot 2 (displayText) only. Slots 0 (name) and 1 (source) are SACRED |
| **D** Labeled link | `@filter`, `@book`, `@adventure`, `@link`, `@5etools` | Translate slot 0 (label) only |

The YAML drives both the translator and (eventually) the renderer fork — one source of truth.

### 4.4 — Glossary is the single source of truth

- One file per 5etools tag category, named to match (e.g. `@spell` → `glossary/fr/spells.json`).
- Keys are 5etools canonical `name` values, audit-confirmed at 97.7% exact-canonical alignment as of v1.
- The translator agent injects relevant glossary slices into the system prompt for each call.
- The renderer fork (planned) reads the same files at runtime — no duplication.

### 4.5 — Renderer fork via plugins, not source edits

5etools' `render.js` has a built-in plugin system (`renderer.addPlugin("string_<tag>", ...)`). We exploit it to ship a single `js/render-i18n.js` file that:

1. Registers a `string_preprocess` plugin to inject `displayText` for category-C tags whose `name` is in the glossary.
2. Registers `string_<tag>` plugins for every category-B ribbon tag (`@h`, `@actSave`, ...).
3. Monkey-patches `Parser.attAbvToFull`, `Parser.numberToText`, etc. for ability/ordinal/damage-type tables.

Result: zero edits to `render.js`, `utils.js`, `parser.js`. Trivial to keep in sync with upstream.

### 4.6 — Backend is a runtime choice, not a phase choice

Three interchangeable backends are exposed; both the initial bulk run and
every subsequent update run can use either real backend. The choice is a
single line in `config/config.yml`.

| Backend | Typical use | Cost |
|---|---|---|
| **Ollama** (local) | Cost-free runs of any size. ~16 GB Q4 model fits on M4 32 GB | Free |
| **Anthropic** (cloud) | Higher quality / faster when local hardware isn't enough | Pay-per-token |
| **Stub** | Pipeline / structural testing — pass-through, no API calls | Free |

Models are configurable per backend (`config.translator.model`). The pipeline
makes no assumption about which backend is used for which phase.

### 4.7 — Flat leaf payload pipeline (v3)

Strings are encoded into a full segment tree by `segments.encode_string()`, but **only visible, translatable leaves that contain at least one word character** are sent to the LLM via `to_leaf_payload()`:

```json
[
  {"id": 0, "text": "The "},
  {"id": 2, "text": "fireball"},
  {"id": 3, "text": " deals fire damage."}
]
```

The LLM sees a flat numbered list of sentence chunks — no nesting, no `type`/`tagName` fields, no structural JSON to misunderstand. It returns the same array with `"text"` values translated. The composer (`segments.compose()`) re-inserts all non-sent nodes (non-translatable, invisible, punctuation-only) byte-identical from the source tree.

**What is excluded from the payload:**
- `translatable: false` nodes (dice expressions, source codes, raw payloads)
- `visible: false` nodes (lookup keys with an explicit displayText, source slots)
- Text nodes containing only punctuation/whitespace (`, ` `. ` etc.) — composer restores these unchanged
- Strings that are **only tags + separators** (`has_prose()` returns False) — skipped entirely; renderer handles localization at display time

**Category-C `key` segments**: the LLM may translate a `key` node's text (used as an inflection signal). The composer compares it against the glossary and emits a bare tag (renderer localizes) or synthesizes a `displayText` only when they diverge.

### 4.8 — Per-string translation with sentence splitting

The pipeline translates **one string per LLM call** (simpler failure isolation than batching). Long strings (> 400 chars) are pre-split at sentence boundaries before encoding, so no single call exceeds ~200 tokens of output. The splitter is tag-aware: it never splits inside a `{@tag ...}` sequence.

After splitting, translated fragments are joined back and stored under the original string key before substitution. Each fragment is cached individually — so if 4 of 5 fragments succeed, those 4 are cached and only the failing one is retried on the next run.

### 4.9 — Priority resolution before LLM call

For each string the pipeline evaluates three sources in strict priority order:

1. **Glossary fast-path** — entire string is an exact (case-insensitive) glossary key → use curated translation, skip LLM. Most impactful for class/subclass feature names.
2. **Fragment cache** — after splitting, each fragment is checked against `i18n/<lang>/_cache/translations.json` before queuing for the LLM. Only successfully translated fragments are written to cache (English fallbacks are never cached). Model name is stored per-entry as metadata.
3. **LLM call** — falls through to the segment pipeline.

Additionally, strings composed entirely of tags and separators (`has_prose() == False`, e.g., `{@spell fireball}` or `{@spell command}, {@spell identify}`) are passed through unchanged — the renderer localises bare Cat-C tags at display time using the glossary.

### 4.10 — Strict structural validation

After each LLM response, `segments.validate()` checks:
- Response is valid JSON and contains every source segment ID.
- Type mismatches are logged but do NOT cause rejection — `compose()` uses the **source tree** for structure and the response only for translated `text` values.

On validation failure (missing IDs or JSON parse error after all retries), the English source is kept as a safe fallback.

## 5. Pipeline data flow

```text
preflight (scripts/preflight.py)        [optional, --skip-preflight to bypass]
        │   walks every data/**/*.json, collects every {@tag} name,
        │   halts if any is missing from tag-policy.yaml. Hard fail.
        │
        ▼
upstream 5etools data/<file>.json
        │
        ▼
   load_source()          # local fork path OR GitHub raw fetch fallback
        │
        ▼
   build_stable_system_prompt()   # computed ONCE per run; byte-identical
        │                          across every call → Ollama KV-cache reuse
        │
        ▼
   for each entry in TRANSLATABLE_ARRAYS:
        │
        ├── _collect_strings()     # depth-first walk, NEVER_TRANSLATE_KEYS
        │                           guards type/colStyles/subclassFeature IDs etc.
        │
        ├── for each unique string:
        │       ├── [priority 1] glossary fast-path: exact key match → translation, skip LLM
        │       ├── [priority 2] translation cache hit → cached translation, skip LLM
        │       ├── has_prose(): tags-only strings → pass through, renderer handles
        │       ├── _split_sentences(): long strings (>400 chars) split at boundaries
        │       └── seg_mod.encode_string() → full segment tree
        │
        ├── _translate_batch() [one string per call by default]
        │       1. glossary slice: scan_text_keyed() (prose) + tag key lookup
        │       2. to_leaf_payload(): extract visible+translatable word-bearing nodes
        │       3. user_prompt = "GLOSSARY:\n  key: val\n\nJSON_TO_TRANSLATE:\n[...]"
        │       4. backend.translate() — Stub | Ollama | Anthropic
        │       5. _tolerant_json(): handles bare objects, mismatched brackets, fences
        │       6. segments.validate() — check all leaf IDs present
        │       7. segments.compose() — source tree + LLM values + glossary logic
        │       8. retry up to max_retries on parse/validation failure
        │       9. cache.put() — write to per-model cache after each success
        │
        ├── join sentence fragments → translations[original_string]
        │       (fragments with any failure excluded from cache)
        │
        └── _substitute_strings() → translated entry
        │
        ▼
   cache.save()              # flush per-model cache (i18n/<lang>/_cache/translations_<model>.json)
        │
        ▼
   glossary.save_dirty()     # persist LLM-proposed entries (source: "llm")
        │
        ▼
   i18n/<lang>/<source_stem>_<model>.json   # output named with model slug
        +
   stdout report + optional --report-json
        +
   --log-dir: one JSON file per LLM call (sources, leaf_payload, raw_out, attempt)
```

## 6. Tag policy at a glance

| Tag | Cat | Prose slots | Glossary file |
|---|---|---|---|
| `@b` / `@i` / `@note` / `@u` / `@s` / `@sub` / `@sup` / `@kbd` / `@code` / `@color` / `@highlight` / `@style` / `@font` / `@comic*` | A | [0] | — |
| `@tip` / `@help` | A | [0, 1] | — |
| `@homebrew` | A | [0, 1] | — |
| `@footnote` | A | [0, 1, 2] | — |
| `@dice` / `@damage` / `@hit` / `@d20` / `@chance` / `@ability` / `@savingThrow` / `@skillCheck` / `@scaledice` / `@dc` | B | — | — |
| `@atk` / `@atkr` / `@h` / `@m` / `@hom` / `@actSave*` / `@actTrigger` / `@actResponse` | B (ribbon) | — | — (localized in renderer) |
| `@unit` / `@area` / `@loader` | B (special) | — | — |
| `@spell` | C | [2] | spells.json |
| `@item` | C | [2] | items.json |
| `@creature` / `@creatureFluff` | C | [2] | creatures.json |
| `@condition` / `@status` / `@disease` | C | [2] | conditions.json |
| `@feat` | C | [2] | feats.json |
| `@class` | C | [2] | classes.json |
| `@subclass` | C | [2] | subclasses.json |
| `@classFeature` | C | [2] | class_features.json |
| `@subclassFeature` | C | [2] | subclass_features.json |
| `@background` | C | [2] | backgrounds.json |
| `@race` / `@raceFluff` | C | [2] | races.json |
| `@language` | C | [2] | languages.json |
| `@optfeature` | C | [2] | optional_features.json |
| `@action` | C | [2] | actions.json |
| `@skill` / `@sense` | C | [2] | skills.json / senses.json |
| `@object` / `@vehicle` / `@vehupgrade` | C | [2] | objects / vehicles |
| `@deity` | C | [2] | deities.json |
| `@trap` / `@hazard` | C | [2] | hazards.json |
| `@variantrule` | C | [2] | variantrules.json |
| `@table` | C | [2] | tables.json |
| `@reward` / `@boon` / `@cult` | C | [2] | rewards / boons |
| `@quickref` | C (special) | [3] | — (custom schema) |
| `@filter` / `@link` / `@book` / `@adventure` / `@5etools` / `@5etoolsImg` / `@5etoolsAudio` | D | [0] | — |

(Full per-tag specs with notes live in `config/tag-policy.yaml`.)

## 7. Glossary system

- **Location**: `i18n/<lang>/glossary/<file>.json`.
- **Keys**: 5etools canonical `name` values (e.g. `"Path of the Berserker"`,
  `"+1 Armor"`, `"Faerie Dragon"`).
- **Values**: objects of the form
  ```json
  {
    "translation": "Voie du berserker",
    "source": "human"
  }
  ```
  The `source` field is mandatory; allowed values: `"human"` (curated, default
  for hand-edits), `"llm"` (auto-generated by the translator, needs review), or
  `"script"` (created/corrected programmatically from an authoritative source,
  e.g. the official SRD via `scripts/srd_glossary_extract.py`). `"script"`
  entries are trusted like `"human"` — they are not part of the review queue and
  the renderer should not flag them. Object form may also carry optional
  `model`, `translated_at`, `pipeline_sha`, and `notes`.
- **Audit script**: `scripts/audit_glossary.py` runs two reports:
    - canonical diff vs upstream 5etools `name` values (renames / orphans /
      gaps);
    - `--by-source` review queue (per-file human/llm/other counts, with the
      llm entries listed for human approval).
- **English source files**: `i18n/en/glossary/` contains auto-generated stubs
  (`source: "en"`) seeded from the upstream `data/` folder by
  `scripts/seed_glossary_en.py`. Each entry also carries a `locations` list of
  source-book references extracted from the 5etools data:
  ```json
  {
    "Beholder": {
      "translation": "Beholder",
      "source": "en",
      "locations": ["MM p.28", "VGtM p.11"]
    }
  }
  ```
  These files are git-ignored (derived data). Re-run the script after upstream
  updates to pick up new entries and locations.
- **Weblate integration** (PO bridge): JSON is the permanent source of truth.
  Gettext PO files are ephemeral intermediates generated on demand and never
  committed:
  - `scripts/weblate/to_po.py` reads EN + lang JSON and writes one `.po` per
    category to `i18n/_po/<lang>/`. With no `--lang` it exports every language
    that has a `glossary/` (en first); `--lang en` emits the bilingual-PO source
    file (every `source:"en"` entry, `msgid == msgstr`, never fuzzy). State
    mapping: `source:"llm"` → `#, fuzzy`
    (Needs editing in Weblate); `source:"human"` → no flag (Translated).
    Source-book locations become `#:` reference lines; metadata
    (`model`, `pipeline_sha`, `translated_at`) is stored as a JSON blob in
    the `#.` extracted comment.
  - `scripts/weblate/from_po.py` reads PO exported from Weblate and merges
    translations back into JSON. Entries without `#, fuzzy` become
    `source:"human"`; fuzzy entries stay `source:"llm"`. Human approval is
    sticky — `source:"human"` is never downgraded by this script.

**Current FR state (v1)**: 1930 entries, 100% migrated to object form,
97.7% exact-canonical match across spells/items/creatures/subclasses; 14
categories seeded, 14 empty stubs awaiting first gap-driven population.

### 7.1 — How the glossary is applied during translation

**Fast path (no LLM)**: if the entire string equals a glossary key (exact, case-insensitive), the curated translation is returned immediately. No LLM call, no encoding. This covers the bulk of short feature/subclass names.

**Slow path (LLM with glossary slice)**: for prose strings, the relevant glossary entries are injected into the **user prompt** (not system prompt — keeps system prompt byte-identical for Ollama KV-cache reuse). The slice is built from two passes:

**Pass 1 — prose scan** (`Glossary.scan_text_keyed`)

A reverse index (lowered-key → set-of-files, with cheap English-plural variant: "Goblins" → "Goblin") is consulted over every `text`-type segment. Returns `{file → {canonical_key}}` so only the matched entries (not whole files) are injected.

**Pass 2 — tag key lookup**

For every category-C tag in the segment tree, the tag's glossary file is looked up for that specific key.

**User prompt structure**

```text
GLOSSARY (use these canonical translations...):
-- spells.json --           ← tag-driven (@spell in string)
  augury -> Augure
  command -> Injonction
-- terminology.json --      ← prose scan matched "saving throw"
  saving throw -> jet de sauvegarde

[JSON segment tree]
/no_think                   ← qwen3-specific: suppress chain-of-thought
```

**System prompt** (see `segments.SYSTEM_PROMPT_BATCH`) is fixed per run. It describes the segment schema, the "edit in place" instruction, explicit rules against translating `type`/`tagName` field values, output format rules, and a worked example.

### 7.2 — Behavior when a tagged term is missing from the glossary

The pipeline auto-fills the glossary using the configured backend's D&D
knowledge. Concretely, for `{@spell SomeRareSpell|PHB}` whose name isn't yet
in `spells.json`:

1. **Translator side** — issues a tight single-name translation call:
   ```text
   SYSTEM: You are translating D&D 5e content names to French.
           Output exactly one line with just the French translation.
           Keep proper nouns (Tasha, Bigby, Mordenkainen, …) identical.
   USER:   TERM: SomeRareSpell
   ```
   The result is written back to `spells.json` as
   ```json
   "SomeRareSpell": {
     "translation": "Quelque sort rare",
     "source": "llm",
     "model": "ollama:gemma3:27b",
     "translated_at": "2026-05-27T08:49:00Z"
   }
   ```
   The data file's tag is left untouched. The new entry is then visible to the
   main string translation in the same call (because we queue the file and
   the dict update is in-memory before the main prompt is built).
2. **Persistence** — at end of run, all glossary files marked dirty by
   auto-fill are written back to disk atomically. Subsequent runs see the
   entries as already-present (no re-translation cost).
3. **Renderer side** (at runtime, post-translation) — the planned
   renderer-fork plugin reads the entry. If `source == "human"` it composes
   displayText as the bare translation. If `source == "llm"` it wraps the
   span in a `<span class="i18n-llm">` (CSS styles it with e.g. a dotted
   underline, and a tooltip shows the English term). Data files are
   never touched again.
4. **Review side** — `scripts/audit_glossary.py --by-source` lists every
   `source: "llm"` entry as the review queue. Approving a translation =
   editing the file, changing `"source": "llm"` to `"source": "human"`.
   That immediately clears the visual marker at next page load — no
   re-translation needed.

**Backends that skip auto-fill**: `StubBackend.can_autofill = False`, so
dry-runs and tests don't pollute the glossary with placeholder entries. Real
backends (Ollama, Anthropic) auto-fill by default.

**Untagged prose mentions**: when an unknown D&D term appears only in prose
(no `@spell` / `@condition` / …), there's no clean per-name boundary, so the
LLM translates it as part of the surrounding sentence and we cannot mark it
with provenance. The audit-script gap count surfaces such terms as glossary
holes once they get tagged somewhere in the corpus, or once a maintainer
notices and promotes them manually.

**Bottom line**: missing glossary entries never break a render and never
block a translation run. They get translated by the LLM, marked as such,
and queue up for human review — fully recoverable, fully transparent.

## 8. Renderer fork plan (separate workstream)

`js/render-i18n.js` — a single file that loads after `render.js`. Responsibilities:

1. **Category-C resolution** — one `string_preprocess` plugin rewrites `{@spell Fireball|PHB}` to `{@spell Fireball|PHB|Boule de Feu}` at render time using `i18n/<lang>/glossary/spells.json`. No-op when slot 2 is already present.
2. **Category-B ribbon localization** — `string_<tag>` plugins for `@h`, `@m`, `@actSave*`, `@actTrigger`, `@actResponse`, `@atk`, `@atkr`. Localized strings come from `i18n/<lang>/locale/ribbons.json`.
3. **Parser tables** — runtime monkey-patches on `Parser.attAbvToFull`, `Parser.numberToText`, `Parser.dmgTypeToFull`, `Parser.skillToExplanation`. Tables in `i18n/<lang>/locale/parser.json`.

Scope estimate: ~12 ribbon strings + 6 parser tables (~80 short translations) + 1 glossary resolver. A few-hundred-line JS file plus JSON data. Zero edits to upstream files.

## 9. Current state (as of v2)

### What works

- **Tag parser**: full `Renderer.splitByTags` + `splitTagByPipe` parity in Python. Round-trip verified.
- **Tag policy YAML**: ~110 tags, fully documented. Pre-flight covers all in-scope tags.
- **Glossary loader**: object schema, case-insensitive lookup, reverse index, `scan_text_keyed`. 1930 FR entries, 29 files.
- **Flat leaf payload** (`segments.to_leaf_payload()`): only visible+translatable word-bearing nodes sent to LLM as `[{id,text}]`. Structural nodes, punctuation-only nodes, and tags-only strings (`has_prose()`) bypass the LLM entirely.
- **Structured segment pipeline** (`segments.py`): encode → flat leaf payload → LLM → compose against source tree. Cat-C glossary-aware composition, robust JSON parsing.
- **Field walker**: strict `NEVER_TRANSLATE_KEYS` (type, colStyles, subclassFeature refs). Tri-state key policy (always/never/inherit).
- **Glossary fast-path** (priority 1): exact-match strings skip the LLM entirely.
- **Translation cache** (priority 2): `i18n/<lang>/_cache/translations.json` — single shared file, committed. Cached at **fragment level** (individual sentences after splitting). Each entry stores `translation`, `model`, `translated_at`. GET checked per fragment before LLM; PUT written per fragment on success (English fallbacks never cached). Partial failure recovery: failed fragments stay uncached, 4/5 successful fragments hit cache on next run. Purge by model: `jq 'with_entries(select(.value.model != "..."))' translations.json`.
- **Sentence splitter**: tag-safe split on `. ? !`, threshold 400 chars. Failed fragments excluded from assembled-string cache entry.
- **KV-cache reuse**: stable system prompt across entire run; glossary slice in user prompt.
- **Structured user prompt**: `GLOSSARY:\n  term: translation\n\nJSON_TO_TRANSLATE:\n[...]` — clear boundary so model never confuses glossary with payload.
- **Glossary format in prompt**: `term: translation` (no file headers) — model-friendly, allows grammatical adaptation (plurals, gender agreement).
- **Robust parser** (`_tolerant_json`): bare `{...}`, `[...]}` bracket mismatch, ``` fences, first-block extraction.
- **Retry + split-on-failure**: up to N retries; batch halved recursively on wholesale failure.
- **Model-aware options**: `think: false` + `/no_think` user-prompt suffix for qwen3 models (auto-detected from model name).
- **Output filenames include model slug**: `cleric-mini_qwen3.6_35b-mlx.json` — different models never overwrite each other.
- **English glossary source files** (`scripts/seed_glossary_en.py`): generates `i18n/en/glossary/` from upstream `data/` — 24 files, ~10k entries, git-ignored, re-runnable. Each entry now includes a `locations` list (`["MM p.28", "VGtM p.11"]`) extracted from the 5etools data. Re-running merges new locations into existing entries without overwriting translations.
- **Weblate PO export** (`scripts/weblate/to_po.py`): converts JSON glossaries to Gettext PO for Weblate import. State mapping: `source:"llm"` → `#, fuzzy`; `source:"human"` → no flag. Source-book locations go into `#:` reference lines; metadata into `#.` as a JSON blob. Output is git-ignored (`i18n/_po/<lang>/`). No `--lang` exports all languages with a `glossary/` (en first); `--lang en` emits the bilingual-PO source file (`msgid == msgstr`, never fuzzy).
- **Weblate PO import** (`scripts/weblate/from_po.py`): reads PO exported from Weblate and merges back into JSON. Entries without `#, fuzzy` become `source:"human"`; fuzzy entries stay `source:"llm"`. Human approval is sticky — never downgraded. Supports `--dry-run`.
- **Backends tested**: qwen3.6:35b-mlx (MLX, Apple Silicon), mistral-nemo:12b, mistral-small:24b, qwen3:32b, gemma3:27b.
- **Renderer plugin** (`js/render-i18n.js`): monkey-patches `_getStripped`, loads glossary bundles, localizes bare Cat-C tags at render time.
- **Browser assets** (`scripts/build_renderer_assets.py`): generates `i18n/web/glossary-<lang>.js` + `tag-glossary-map.js`. **Gitignored** (derived; regenerate with `python scripts/build_renderer_assets.py`).
- **HTML injector** (`scripts/inject_renderer.py`): adds the three `<script>` tags to 5etools HTML pages.
- **LLM auto-fill** (Cat-C missing terms): translates via backend, writes `source: "llm"` entry, persists at end of run. Stub backend skips.
- **Audit** (`scripts/audit_glossary.py --by-source`): review queue of all `source: "llm"` entries.

### Ollama configuration notes

| Parameter | Value | Rationale |
|---|---|---|
| `num_ctx` | 8192 | Covers system prompt (~600 tok) + glossary + leaf payload + output |
| `num_predict` | 800 | ~65s worst-case at 12 tok/s; enough for any single paragraph |
| `call_timeout` | 600s | Hard hang-detector only; normal calls finish in <120s |
| `keep_alive` | 30m | Keeps model resident between calls; no reload penalty |
| `repeat_penalty` | 1.15 | Discourages repetition loops on long paragraphs |
| `think` | false | Suppresses qwen3 chain-of-thought via API |
| `/no_think` | user prompt suffix | Belt-and-suspenders for qwen3 in-context suppression |

**Apple Silicon note**: MLX-quantised models (e.g. `qwen3:27b-mlx`, `qwen3.6:35b-mlx`) run entirely on Metal GPU and are significantly faster than CPU inference. Prefer `*-mlx` tags when available. Very large models (35B+) may produce occasional output instability due to memory pressure; prefer 27B for reliability.

### What's TODO

- **Translation index** (`translation-index.json`): per-entry hash + status so re-runs are incremental and glossary corrections trigger only-affected re-translation.
- **Renderer fork** (`js/render-i18n.js`): functional but not wired into a deployed 5etools instance. Needs `<span class="i18n-llm">` for LLM-sourced entries.
- **Field walker coverage**: `startingEquipment.default[]`, `multiclassing.entries`, table `rows`, monster `trait.entries`. Add as gaps surface.
- **CI mode**: GitHub Actions workflow that runs the pipeline on upstream changes and opens a PR.
- **Subclass dual-name handling**: `@subclass` uses `shortName`; headings use full `name`. Renderer plugin needs a side-index.
- **Generic-name fallback for parenthesized variants**: `{@creature Faerie Dragon (Blue)|MM}` should resolve `Faerie Dragon` when the variant isn't in the glossary.
- **Weblate / community translation**: full round-trip implemented. `to_po.py` + `from_po.py` scripts, plus two GitHub Actions workflows: `weblate-export.yml` (auto-pushes PO to `weblate` branch on glossary changes) and `weblate-import.yml` (manual trigger, reads PO from `weblate` branch, opens a PR with JSON updates).
- **`data/generated/**` and `foundry-*.json`**: auto-regenerated / VTT-only. Decision parked.
- **Glossary completeness**: many domain names, feature names, and class features not yet in the glossary. Each gap = 1 extra LLM call. Filling the glossary directly improves speed and consistency.
- **Pre-fill glossary script** (`scripts/prefill_glossary.py`): ✓ implemented. Scans `i18n/en/glossary/` for keys not yet translated in `i18n/<lang>/glossary/` (absent or `source:"en"`), sends them in batches of 50 to the LLM with **category-specific system prompts**, and writes results back with `source:"llm"`. Three prompt styles: `proper_noun` (spells, creatures, items — noun only, no article), `game_term` (conditions, skills, actions — prefer official rulebook term), `feature` (class features, feats, backgrounds — nominal phrase). Once run, bare-tag strings like `{@spell fireball}` are covered by the glossary fast-path and never reach the main translation LLM. Workflow: `prefill_glossary.py → audit_glossary.py → translate.py`.

### Known limitations

- One string per LLM call. Cross-string consistency relies on glossary injection. Batching is supported in code (`BATCH_TOKEN_BUDGET`) but disabled by default (set to 1) because single-string failures don't cascade.
- `data/book/**` and `data/adventure/**` in scope structurally but deferred for initial bulk run (cost/time).

## 10. How to run

All commands are run from the **repo root** (scripts live at `scripts/`, venv at `i18n/.venv/`).

```bash
# One-time setup
cd i18n && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && cd ..

# Dry-run (stub backend, no API calls, verifies pipeline end-to-end)
i18n/.venv/bin/python scripts/translate.py \
  --source i18n/_compare/_input/cleric-mini.json --dry-run --no-glossary-save --skip-preflight

# Real run on a test fixture
i18n/.venv/bin/python scripts/translate.py \
  --source i18n/_compare/_input/cleric-mini.json \
  --model mistral-small:24b \
  --out /tmp/test_FR.json \
  --report-json /tmp/test_report.json \
  --log-dir /tmp/test_logs \
  --no-glossary-save --skip-preflight

# Full file run (saves glossary, runs preflight)
i18n/.venv/bin/python scripts/translate.py \
  --source data/class/class-cleric.json \
  --model mistral-small:24b

# Audit glossary against canonical 5etools names
i18n/.venv/bin/python scripts/audit_glossary.py

# Rebuild browser glossary bundles (after editing any glossary file)
i18n/.venv/bin/python scripts/build_renderer_assets.py
```

**Key CLI flags:**

| Flag | Default | Effect |
|---|---|---|
| `--source` | required | 5etools-relative path, local `_compare/` path, or `i18n/`-relative path |
| `--model` | from config.yml | Override Ollama model |
| `--backend` | from config.yml | `stub`, `ollama`, `anthropic` |
| `--lang` | `fr` | Target language |
| `--limit N` | off | Translate only first N entries per array (fast iteration) |
| `--out` | auto | Output path |
| `--report-json` | off | Machine-readable summary |
| `--log-dir` | off | Per-call JSON dumps (sources, tree, raw LLM output) |
| `--no-glossary-save` | off | Don't persist LLM-proposed entries |
| `--skip-preflight` | off | Skip unknown-tag scan |
| `--max-retries N` | 2 | Retries on malformed JSON |
| `--call-timeout SEC` | 600 | HTTP timeout override |

**Config knobs** (`i18n/config/config.yml`):

```yaml
translator:
  backend: ollama
  model: mistral-small:24b
  base_url: http://localhost:11434
  num_ctx: 8192
  num_predict: 800       # max output tokens per call (~65s worst case)
  call_timeout: 600      # hang-detector only
  keep_alive: "30m"

languages:
  fr:
    model: mistral-small:24b   # per-language override
```

For Anthropic: `export ANTHROPIC_API_KEY=sk-ant-...`

**Reading a log file** (`--log-dir`): each `batch_NNNNN_retry_N.json` contains:
- `sources`: list of English strings in this call
- `trees`: the encoded segment JSON sent to the LLM
- `raw_out`: raw LLM response (before parse)
- `attempt`: 0 = first try, 1+ = retry

## 11. References — key files

| File | Role |
|---|---|
| `i18n/config/tag-policy.yaml` | Per-tag categorization. Single source of truth for tag handling. Heavily commented. |
| `i18n/config/config.yml` | Runtime config: backend, model, batch size. |
| `scripts/tag_parser.py` | Lexer + pipe-splitter + policy loader. Mirrors `js/render.js` parsing. |
| `scripts/glossary.py` | Glossary loader with case-insensitive lookup. |
| `scripts/backends.py` | Translation backends (stub / ollama / anthropic). |
| `scripts/translate.py` | Main entry point: walk → translate → validate → save. |
| `scripts/audit_glossary.py` | Canonical-name diff against upstream 5etools data. |
| `scripts/seed_glossary_en.py` | Generate `i18n/en/glossary/` with locations from upstream `data/`. |
| `scripts/prefill_glossary.py` | LLM-fill missing glossary entries per category. |
| `scripts/weblate/to_po.py` | Export JSON glossaries to Gettext PO for Weblate. |
| `scripts/weblate/from_po.py` | Import Weblate-reviewed PO translations back to JSON. |
| `i18n/fr/glossary/*.json` | The FR glossary (source of truth for all translations). |

## 12. Open questions / future decisions

- **Repo visibility** (private vs. public): start private due to WotC IP sensitivity; revisit when the project matures.
- **Distribution model**: self-hosted instance, downloadable Foundry pack, or both?
- **Locale switcher UI** in the renderer fork: dropdown in the navbar, URL param, or both?
- **Generic-vs-specific item resolution strategy**: when canonical data has both `"Armor of Resistance"` (generic) and per-damage-type variants, should the renderer prefer one? See §9 TODO.
