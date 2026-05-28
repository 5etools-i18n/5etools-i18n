# AGENTS.md

This repository translates the [5etools](https://github.com/5etools-mirror-3/5etools-src) D&D dataset into multiple languages. The upstream 5etools source is a **git submodule** at `5etools-src/`. All translation work lives under `i18n/`.

## Repo layout

```text
.
├── 5etools-src/       # upstream 5etools — git submodule (DO NOT EDIT)
├── scripts/           # translation pipeline scripts (Python)
├── js/
│   └── render-i18n.js # our only JS addition — runtime localisation plugin
├── i18n/              # all translation data + config
│   ├── SPEC.md        # project goals, design decisions, current state — READ FIRST
│   ├── DEPLOY.md      # how to build and deploy the localised site
│   ├── upstream.lock  # pinned upstream SHA + tag
│   ├── config/
│   └── fr/            # French translations + glossary
├── Dockerfile.i18n    # language-agnostic multi-stage Docker build
└── .github/workflows/
    └── deploy-cf-pages.yml  # Cloudflare Pages CI deploy
```

## Where to start

**Read `i18n/SPEC.md` first.** It captures the project goals, design decisions, repo layout, current state, and TODO list.

## Quick orientation

- **Upstream 5etools code/data**: `5etools-src/`. Do not modify.
- **Translation pipeline**: `i18n/`. Self-contained Python project with its own venv.
- **Renderer plugin**: `js/render-i18n.js` — our only addition outside `i18n/`.
- **Build + deploy**: see `i18n/DEPLOY.md`.

## Don'ts

- Don't edit anything inside `5etools-src/` — it is the upstream submodule.
- Don't modify `5etools-src/js/render.js`, `utils.js`, or `parser.js`. The renderer plugin uses the plugin system, not source edits.
- Don't translate `5etools-src/data/generated/**` or any `foundry-*.json` files.
- Don't push to the GitHub remote without the user's explicit instruction.

## Working with the pipeline

```bash
# From repo root:
i18n/.venv/bin/python scripts/translate.py --source data/class/class-barbarian.json --dry-run
```

See `i18n/SPEC.md` §10 for the full quickstart.

## Updating upstream

```bash
cd 5etools-src
git fetch --tags
git checkout v2.29.0          # new upstream release
cd ..
# Update i18n/upstream.lock with new SHA + tag
# Run: git diff <old-sha> <new-sha> -- data/ to see what changed
# Re-translate changed files as needed
```
