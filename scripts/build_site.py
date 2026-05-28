"""Build a self-contained, deployable site directory for one language.

Steps
-----
1. Copy the fork root into <out>/, excluding i18n/, node_modules/, .git/, dist/.
2. Overlay i18n/<lang>/data/ on top of <out>/data/  (translated files win;
   untranslated English files remain as fallback).
3. Generate browser glossary bundles into <out>/i18n/web/  via
   build_renderer_assets.py.
4. Inject the render-i18n.js plugin <script> tags into every HTML page via
   inject_renderer.py.
5. Patch <out>/js/utils.js: set DEPLOYED_IMG_ROOT (if --img-root given) and
   IS_DEPLOYED (if --version given).
6. Inject NitroAds <script> tag into every HTML <head> if the NITROADS_ID
   environment variable is set.

Usage
-----
From the repo root:

    # Minimal (no images, no ads)
    python i18n/scripts/build_site.py --lang fr --out dist/fr

    # Full (upstream images + ads)
    NITROADS_ID=12345 \\
    python i18n/scripts/build_site.py --lang fr --out dist/fr \\
        --img-root https://raw.githubusercontent.com/5etools-mirror-3/5etools-img/main/ \\
        --version v1.0.0

Called by Dockerfile.i18n and .github/workflows/deploy-cf-pages.yml.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from paths import I18N_ROOT, REPO_ROOT, UPSTREAM_ROOT, SCRIPTS_DIR  # noqa: E402

# Directories / patterns excluded from the base copy.
_COPY_IGNORE = shutil.ignore_patterns(
    "node_modules",
    ".git",
    ".DS_Store",
    "Thumbs.db",
)

# Regex that matches the NitroAds consent snippet in index.html so we can
# detect it; we don't strip it — it degrades gracefully when nitroAds is absent
# and works correctly when the user's own NitroAds script is present.
_NITROADS_SCRIPT_RE = re.compile(
    r'<script[^>]+src=["\']https://s\.nitropay\.com/ads-[^"\']+["\'][^>]*/?>',
    re.IGNORECASE,
)

_DEPLOYED_IMG_ROOT_RE = re.compile(
    r"(globalThis\.DEPLOYED_IMG_ROOT\s*=\s*)undefined(;)",
)
_IS_DEPLOYED_RE = re.compile(
    r"(globalThis\.IS_DEPLOYED\s*=\s*)undefined(;)",
)


# ---------------------------------------------------------------------------
# Step 1 — copy fork root
# ---------------------------------------------------------------------------

def copy_fork(out: Path) -> None:
    print(f"[build] copying upstream ({UPSTREAM_ROOT.name}) → {out}")
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(UPSTREAM_ROOT, out, ignore=_COPY_IGNORE)

    # Overlay our custom JS additions (render-i18n.js etc.) from REPO_ROOT/js/.
    # In the submodule layout REPO_ROOT/js/ holds only our files; in the legacy
    # fork layout this is a no-op because those files are already in UPSTREAM_ROOT.
    our_js = REPO_ROOT / "js"
    if our_js.is_dir() and UPSTREAM_ROOT != REPO_ROOT:
        dest_js = out / "js"
        dest_js.mkdir(parents=True, exist_ok=True)
        for src_file in our_js.iterdir():
            if src_file.is_file():
                shutil.copy2(src_file, dest_js / src_file.name)
                print(f"[build] added {src_file.name} → {dest_js.relative_to(out)}/")

    print(f"[build] base copy done")


# ---------------------------------------------------------------------------
# Step 2 — overlay translated data
# ---------------------------------------------------------------------------

def overlay_data(lang: str, out: Path) -> None:
    src = I18N_ROOT / lang / "data"
    if not src.is_dir():
        print(f"[build] no translated data found at {src}, skipping overlay")
        return
    dst = out / "data"
    count = 0
    for src_file in src.rglob("*.json"):
        rel = src_file.relative_to(src)
        dst_file = dst / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        count += 1
    print(f"[build] overlaid {count} translated data file(s) from i18n/{lang}/data/")


# ---------------------------------------------------------------------------
# Step 3 — browser glossary bundles
# ---------------------------------------------------------------------------

def build_renderer_assets(lang: str, out: Path) -> None:
    # Place glossary bundles in js/ alongside the other site JS, so there is
    # no i18n/ subdirectory in the built output.
    js_dir = out / "js"
    script = SCRIPTS_DIR / "build_renderer_assets.py"
    cmd = [sys.executable, str(script), "--lang", lang, "--web-dir", str(js_dir)]
    print(f"[build] generating glossary bundles → {js_dir}")
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------------------
# Step 4 — inject render-i18n.js into HTML pages
# ---------------------------------------------------------------------------

def inject_renderer(lang: str, out: Path) -> None:
    script = SCRIPTS_DIR / "inject_renderer.py"
    cmd = [
        sys.executable, str(script),
        "--lang", lang,
        "--root", str(out),
        "--assets-dir", "js",   # bundles live in js/, not i18n/web/
    ]
    print(f"[build] injecting render-i18n.js into HTML pages")
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------------------
# Step 5 — patch js/utils.js
# ---------------------------------------------------------------------------

def patch_utils(out: Path, img_root: str | None, version: str | None) -> None:
    utils_js = out / "js" / "utils.js"
    if not utils_js.exists():
        print(f"[build] WARNING: {utils_js} not found, skipping patch", file=sys.stderr)
        return

    text = utils_js.read_text()
    changed = False

    if img_root:
        new_text = _DEPLOYED_IMG_ROOT_RE.sub(
            lambda m: f'{m.group(1)}"{img_root}"{m.group(2)}', text
        )
        if new_text != text:
            text = new_text
            changed = True
            print(f"[build] patched DEPLOYED_IMG_ROOT = {img_root!r}")
        else:
            print("[build] WARNING: DEPLOYED_IMG_ROOT pattern not found in utils.js",
                  file=sys.stderr)

    if version:
        new_text = _IS_DEPLOYED_RE.sub(
            lambda m: f'{m.group(1)}"{version}"{m.group(2)}', text
        )
        if new_text != text:
            text = new_text
            changed = True
            print(f"[build] patched IS_DEPLOYED = {version!r}")
        else:
            print("[build] WARNING: IS_DEPLOYED pattern not found in utils.js",
                  file=sys.stderr)

    if changed:
        utils_js.write_text(text)


# ---------------------------------------------------------------------------
# Step 6 — inject NitroAds script tag
# ---------------------------------------------------------------------------

def inject_nitroads(out: Path, nitroads_id: str) -> None:
    """Prepend the NitroAds loader <script> to every HTML page's <head>."""
    snippet = (
        f'\n    <script src="https://s.nitropay.com/ads-{nitroads_id}.js"'
        f' async></script>'
    )
    pages = sorted(out.glob("*.html")) + sorted(out.glob("*/index.html"))
    count = 0
    for page in pages:
        html = page.read_text()
        # Insert just before </head> so it loads early but non-blocking.
        if "</head>" in html and f"ads-{nitroads_id}.js" not in html:
            html = html.replace("</head>", f"{snippet}\n</head>", 1)
            page.write_text(html)
            count += 1
    print(f"[build] injected NitroAds script (id={nitroads_id}) into {count} HTML page(s)")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build a deployable site directory for one language."
    )
    ap.add_argument("--lang", default="fr", help="target language code (default: fr)")
    ap.add_argument("--out", required=True, help="output directory (e.g. dist/fr)")
    ap.add_argument(
        "--img-root",
        default=None,
        help="URL to patch into DEPLOYED_IMG_ROOT in js/utils.js. "
             "E.g. https://raw.githubusercontent.com/5etools-mirror-3/5etools-img/main/",
    )
    ap.add_argument(
        "--version",
        default=None,
        help="version string to patch into IS_DEPLOYED in js/utils.js (e.g. v1.0.0)",
    )
    args = ap.parse_args()

    out = Path(args.out).resolve()
    nitroads_id = os.environ.get("NITROADS_ID", "").strip()

    copy_fork(out)
    overlay_data(args.lang, out)
    build_renderer_assets(args.lang, out)
    inject_renderer(args.lang, out)
    patch_utils(out, args.img_root, args.version)

    if nitroads_id:
        inject_nitroads(out, nitroads_id)
    else:
        print("[build] NITROADS_ID not set — skipping ad script injection")

    print(f"\n[build] done → {out}")


if __name__ == "__main__":
    main()
