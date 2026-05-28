# i18n — 5etools translation pipeline

Multilingual translation infrastructure for [5etools](https://github.com/5etools-mirror-3/5etools-src). All design rationale lives in [`SPEC.md`](./SPEC.md).

## Quickstart

```bash
# One-time setup (from repo root)
cd i18n && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && cd ..

# 1. Generate English glossary source files (once, or after upstream update)
i18n/.venv/bin/python scripts/seed_glossary_en.py

# 2. Pre-fill target-language glossary with LLM (run before translating)
i18n/.venv/bin/python scripts/prefill_glossary.py --lang fr --dry-run   # preview
i18n/.venv/bin/python scripts/prefill_glossary.py --lang fr             # fill

# 3. Audit and correct LLM-generated glossary entries
i18n/.venv/bin/python scripts/audit_glossary.py --lang fr --by-source

# 4. Translate a file (dry-run: no API calls, validates pipeline end-to-end)
i18n/.venv/bin/python scripts/translate.py --source data/class/class-cleric.json --lang fr --dry-run

# 5. Real run (requires Ollama running locally with your model)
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
├── (scripts/ lives at repo root — see below)
├── en/                  # English glossary source files (git-ignored, auto-generated)
│   └── glossary/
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
├── seed_glossary_en.py       # generate English source files from 5etools data/
├── prefill_glossary.py       # LLM-fill missing glossary entries
├── audit_glossary.py         # review queue for source:"llm" entries
├── build_renderer_assets.py  # bundle glossary into browser JS
└── build_site.py             # full dist/ builder
```

The venv and `requirements.txt` remain in `i18n/` — run scripts with `i18n/.venv/bin/python scripts/<name>.py`.

## Switching backends

Edit `config/config.yml`:

```yaml
translator:
  backend: ollama          # stub | ollama | anthropic
  model: gemma3:27b        # for ollama
```

For Anthropic, also `export ANTHROPIC_API_KEY=...`.

## Deploying the site

See [`DEPLOY.md`](./DEPLOY.md) for the full build + deploy guide (local serve,
Docker, and Cloudflare Pages CI).

## Status

v3 — pipeline functional end-to-end with Ollama (MLX models on Apple Silicon validated). Flat leaf payload, fragment-level cache, glossary pre-fill script. See [`SPEC.md` §9](./SPEC.md#9-current-state-as-of-v2) for the full status and TODO list.
