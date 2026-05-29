"""Inject the i18n renderer plugin into every 5etools HTML page.

Idempotent: re-running on already-injected pages is a no-op (we check
for a marker comment).

What it injects (after the existing <script src="js/render.js"> line):

    <!-- i18n:begin -->
    <script type="text/javascript" defer src="i18n/web/tag-glossary-map.js"></script>
    <script type="text/javascript" defer src="i18n/web/glossary-fr.js"></script>
    <script type="text/javascript" defer src="js/render-i18n.js"></script>
    <!-- i18n:end -->

The default bundle is `glossary-fr.js`. Pass `--lang de` to inject the
German bundle instead. To inject multiple languages, run the script
multiple times — each lang's <script> tag is added separately between
the markers.

Reversal: pass `--remove` to strip every i18n:begin/i18n:end block.

Usage:
    .venv/bin/python scripts/inject_renderer.py            # inject FR into fork root
    .venv/bin/python scripts/inject_renderer.py --lang de  # inject DE
    .venv/bin/python scripts/inject_renderer.py --root /path/to/dist  # target a build dir
    .venv/bin/python scripts/inject_renderer.py --remove   # clean up
    .venv/bin/python scripts/inject_renderer.py --dry-run  # show what'd change
"""

from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

from paths import I18N_ROOT, UPSTREAM_ROOT  # noqa: E402

# Accept both 'js/render.js' (top-level pages) and '/js/render.js'
# (subdirectory pages like spells/index.html). Group 2 captures the
# leading '/' (if any) so we can mirror it on the i18n script tags.
RENDER_JS_RE = re.compile(
    r'^([ \t]*)<script[^>]*\bsrc=["\'](/?)js/render\.js["\'][^>]*>\s*</script>\s*$',
    re.MULTILINE,
)
BLOCK_RE = re.compile(
    r"\n[ \t]*<!--\s*i18n:begin\s*-->\n.*?\n[ \t]*<!--\s*i18n:end\s*-->",
    re.DOTALL,
)


def build_block(indent: str, prefix: str, lang: str, assets_dir: str = "i18n/web") -> str:
    assets_dir = assets_dir.rstrip("/")
    return (
        f"\n{indent}<!-- i18n:begin -->\n"
        f"{indent}<script type=\"text/javascript\" defer src=\"{prefix}{assets_dir}/tag-glossary-map.js\"></script>\n"
        f"{indent}<script type=\"text/javascript\" defer src=\"{prefix}{assets_dir}/glossary-{lang}.js\"></script>\n"
        f"{indent}<script type=\"text/javascript\" defer src=\"{prefix}js/render-i18n.js\"></script>\n"
        f"{indent}<!-- i18n:end -->"
    )


def process(html: str, lang: str, remove: bool, assets_dir: str = "i18n/web") -> tuple[str, str]:
    """Return (new_html, action) — action is 'unchanged' | 'injected' | 'removed' | 'no-target'."""
    if remove:
        new = BLOCK_RE.sub("", html)
        return (new, "removed") if new != html else (html, "unchanged")

    if BLOCK_RE.search(html):
        # Already injected. Strip + re-inject so we cleanly upgrade lang/order.
        stripped = BLOCK_RE.sub("", html)
        new_html, action = process(stripped, lang, remove=False, assets_dir=assets_dir)
        return new_html, ("re-injected" if action == "injected" else action)

    m = RENDER_JS_RE.search(html)
    if not m:
        return html, "no-target"
    indent, prefix = m.group(1), m.group(2)
    block = build_block(indent, prefix, lang, assets_dir)
    insertion_at = m.end()
    new = html[:insertion_at] + block + html[insertion_at:]
    return new, "injected"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="fr", help="bundle to inject (default fr)")
    ap.add_argument("--root", default=None,
                    help="root directory to scan for HTML pages (default: fork root)")
    ap.add_argument("--assets-dir", default="i18n/web",
                    help="path (relative to each HTML page) where the glossary .js "
                         "bundles live (default: i18n/web). Use 'js' when bundles "
                         "are placed in the site's js/ directory.")
    ap.add_argument("--remove", action="store_true",
                    help="strip every previously-injected block; ignores --lang")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    root = Path(args.root).resolve() if args.root else UPSTREAM_ROOT
    pages = sorted(root.glob("*.html")) + sorted(root.glob("*/index.html"))
    if not pages:
        print(f"[inject] no .html pages found under {root}", file=sys.stderr)
        sys.exit(1)

    counts = {"unchanged": 0, "injected": 0, "re-injected": 0,
              "removed": 0, "no-target": 0}
    for page in pages:
        html = page.read_text()
        new, action = process(html, args.lang, args.remove, assets_dir=args.assets_dir)
        counts[action] = counts.get(action, 0) + 1
        if action not in ("unchanged", "no-target"):
            print(f"  [{action:11}] {page.relative_to(root)}")
            if not args.dry_run:
                page.write_text(new)

    print(f"\n[inject] summary: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    if args.dry_run:
        print("[inject] dry-run: no files written.")


if __name__ == "__main__":
    main()
