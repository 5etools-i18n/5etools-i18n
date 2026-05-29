# Deploying the localised site

This document covers how to build and serve a language-specific copy of 5etools.
All commands are run from the **repo root** (not `i18n/`).

---

## Repo structure

```
5e-translator-2/
├── 5etools-src/       ← git submodule (upstream, read-only)
├── js/render-i18n.js  ← our runtime localisation plugin
├── i18n/              ← all translation work
└── Dockerfile.i18n
```

After cloning, initialise the submodule:

```bash
git clone <your-repo-url>
cd 5e-translator-2
git submodule update --init --recursive
```

## How the build works

`scripts/build_site.py` produces a self-contained `dist/<lang>/` directory:

1. Copies `5etools-src/` (all upstream HTML, JS, CSS, English data)
2. Copies `js/render-i18n.js` on top
3. Overlays translated data from `i18n/<lang>/data/` (French wins; English stays as fallback)
4. Generates browser glossary bundles into `dist/<lang>/js/`
5. Injects `render-i18n.js` into every HTML page
6. Patches `js/utils.js` with the image CDN URL (so creature art loads)
7. Injects your NitroAds `<script>` tag if `NITROADS_ID` is set

`dist/` is gitignored — it is always a derived artifact.

---

## Option A — Local build + serve

Useful for development and testing before deploying.

```bash
# One-time venv setup (if not already done)
cd i18n && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && cd ..

# Build the French site
i18n/.venv/bin/python scripts/build_site.py \
  --lang fr \
  --out  dist/fr \
  --img-root https://raw.githubusercontent.com/5etools-mirror-3/5etools-img/main/

# Serve it
cd dist/fr && npx http-server -c-1 --cors --port 5050
```

Open [http://localhost:5050?lang=fr](http://localhost:5050?lang=fr) in your browser.
The `?lang=fr` URL parameter activates the runtime glossary lookup in `render-i18n.js`.

**With your own NitroAds script:**

```bash
NITROADS_ID=your-id i18n/.venv/bin/python scripts/build_site.py \
  --lang fr \
  --out  dist/fr \
  --img-root https://raw.githubusercontent.com/5etools-mirror-3/5etools-img/main/
```

---

## Option B — Docker (local or self-hosted VPS)

Produces the same result as Option A but packaged in the same Alpine + Lighttpd
image that upstream 5etools uses.

```bash
# Build the image (French, default)
docker build -f Dockerfile.i18n -t 5etools-fr .

# Build for another language
docker build -f Dockerfile.i18n --build-arg LANG=de -t 5etools-de .

# Run locally
docker run --rm -p 5050:80 5etools-fr
# Open http://localhost:5050?lang=fr

# Pass NitroAds ID at build time
docker build -f Dockerfile.i18n \
  --build-arg LANG=fr \
  --build-arg NITROADS_ID=your-id \
  -t 5etools-fr .
```

To deploy on a VPS, push the image to a registry (e.g. GHCR) and `docker pull` +
`docker run` on the server. Put Cloudflare in front for free HTTPS + CDN.

---

## Option C — Cloudflare Pages (CI/CD, recommended)

Every push to `main` that touches `i18n/**` triggers
`.github/workflows/deploy-cf-pages.yml` automatically.

### One-time setup

1. **Create a Cloudflare Pages project** named `5etools-fr` in your Cloudflare
   dashboard (Pages → Create a project → Direct Upload, then switch to Git
   after the first deploy, or use the workflow below from the start).

2. **Add three secrets** to the GitHub repo
   (`Settings → Secrets and variables → Actions`):

   | Secret name | Where to find it |
   |---|---|
   | `CLOUDFLARE_ACCOUNT_ID` | Cloudflare dashboard → right sidebar on the Pages overview |
   | `CLOUDFLARE_API_TOKEN` | Cloudflare → My Profile → API Tokens → Create Token → "Edit Cloudflare Workers" template is enough |
   | `NITROADS_ID` | Your NitroAds account ID (optional — omit to deploy without ads) |

3. Push any change to `i18n/**` on `main`, or trigger the workflow manually
   from the Actions tab.

### Manual trigger

```
GitHub → Actions → "Build and Deploy to Cloudflare Pages" → Run workflow
```

You can override the language via the `lang` input (default: `fr`).

### What the workflow does

```
checkout → pip install → build_site.py --lang fr --out dist/fr → wrangler pages deploy dist/fr
```

The `--img-root` is set to the upstream image CDN automatically. The
`NITROADS_ID` secret is passed as an environment variable to `build_site.py`.

---

---

## Updating to a new upstream release

```bash
# See what's new
cd 5etools-src && git fetch --tags && git tag | sort -V | tail -5

# Pin to the new release
git checkout v2.29.0
cd ..

# See which data files changed (= translation candidates)
# The pinned commit is tracked by git — compare the old submodule SHA to the new one:
git -C 5etools-src diff <old-sha>..<new-sha> -- data/

# Re-translate the changed files
i18n/.venv/bin/python scripts/translate.py \
  --source data/class/class-cleric.json --model gemma3:27b
```

The upstream version is pinned via the git submodule — `git submodule status` shows the current SHA.

---

## Build flags reference

| Flag | Default | Effect |
|---|---|---|
| `--lang` | `fr` | Language to build |
| `--out` | required | Output directory |
| `--img-root` | unset | Patch `DEPLOYED_IMG_ROOT` in `js/utils.js`; images load from this URL |
| `--version` | unset | Patch `IS_DEPLOYED` in `js/utils.js` (e.g. `v1.0.0`) |
| `NITROADS_ID` env var | unset | If set, injects `<script src="https://s.nitropay.com/ads-<id>.js">` into every HTML page |
