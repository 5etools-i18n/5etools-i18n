"""Pre-flight scanner: confirm tag-policy.yaml covers every {@tag} used
in the upstream 5etools data, before any translation run starts.

If unknown tags are found, the script prints:
  - the unknown tag names (with frequencies and example files),
  - a ready-to-paste YAML template the maintainer can drop into
    config/tag-policy.yaml,
and exits with status 1. translate.py calls this before each run.

Run standalone:
    .venv/bin/python scripts/preflight.py
    .venv/bin/python scripts/preflight.py --skip data/generated --skip data/foundry
"""

from __future__ import annotations
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from paths import I18N_ROOT, UPSTREAM_ROOT  # noqa: E402
DATA_DIR = UPSTREAM_ROOT / "data"

from tag_parser import TagPolicy, lex_tokens, TagToken  # noqa: E402


# Filenames / path fragments we always skip. `data/generated/` and
# `foundry-*.json` are auto-regenerated artifacts; see SPEC.md §2 ("deferred
# decisions").
DEFAULT_SKIP_PATTERNS = (
    "data/generated",
    "/foundry-",
)


# Fast tag-name regex — we only need NAMES for preflight, not full tokens.
# Matches `{@name ...}` where `name` is one or more non-space chars.
_TAG_NAME = re.compile(r"\{(@[A-Za-z][A-Za-z0-9]*)")


def collect_tag_names_fast(path: Path) -> Counter:
    """Cheap pass: tag names + counts from a single JSON file's raw text."""
    try:
        text = path.read_text()
    except Exception as e:
        print(f"  [warn] cannot read {path}: {e}", file=sys.stderr)
        return Counter()
    return Counter(_TAG_NAME.findall(text))


def should_skip(path: Path, skip_patterns: tuple[str, ...]) -> bool:
    s = str(path)
    return any(pat in s for pat in skip_patterns)


def scan_all(data_dir: Path, skip_patterns: tuple[str, ...]) -> tuple[Counter, dict[str, set[str]]]:
    """Walk every *.json under data/. Returns:
        - global tag-name counter
        - per-tag set of files containing it (capped to 5 examples each)
    """
    totals: Counter = Counter()
    examples: dict[str, set[str]] = defaultdict(set)
    for path in sorted(data_dir.rglob("*.json")):
        if should_skip(path, skip_patterns):
            continue
        counts = collect_tag_names_fast(path)
        rel = str(path.relative_to(data_dir))
        for name, n in counts.items():
            totals[name] += n
            if len(examples[name]) < 5:
                examples[name].add(rel)
    return totals, examples


def category_for(tag_name: str) -> str:
    """Best-guess category for a brand-new tag, based on name conventions.
    Used only to suggest a default in the YAML template."""
    n = tag_name.lstrip("@").lower()
    if n in {"b", "i", "u", "s", "sub", "sup", "italic", "bold", "note", "tip", "help",
            "footnote", "comic", "homebrew", "color", "highlight", "kbd", "code"}:
        return "A"
    if n in {"dice", "damage", "hit", "dc", "d20", "atk", "atkr", "ability",
            "savingthrow", "skillcheck", "chance", "scaledice", "h", "m", "hom",
            "actsave", "actsavefail", "actsavesuccess", "acttrigger", "actresponse"}:
        return "B"
    if n in {"filter", "link", "book", "adventure", "5etools", "5etoolsimg", "5etoolsaudio"}:
        return "D"
    return "C"


def yaml_template(unknown: list[tuple[str, int]], examples: dict[str, set[str]]) -> str:
    """Build a YAML snippet the maintainer can paste into tag-policy.yaml."""
    lines = [
        "# === Unknown tags found by preflight ===",
        "# Paste these under the matching top-level section in",
        "# config/tag-policy.yaml, then re-run preflight.",
        "# Categories: A=formatting, B=mechanical, C=content-link, D=labeled-link",
        "",
    ]
    for name, n in unknown:
        cat = category_for(name)
        ex = ", ".join(sorted(examples.get(name, set()))[:3])
        lines.append(f'  "{name}":')
        lines.append(f"    category: {cat}      # ?? please confirm")
        lines.append(f'    notes: "Seen {n} time(s). Example file(s): {ex}"')
        if cat == "C":
            lines.append(f'    # glossary_file: <create + reference an i18n/<lang>/glossary/<file>.json>')
        lines.append("")
    return "\n".join(lines)


def run(skip_patterns: tuple[str, ...]) -> int:
    if not DATA_DIR.is_dir():
        print(f"  data dir not found: {DATA_DIR}", file=sys.stderr)
        return 2

    policy = TagPolicy.load(I18N_ROOT / "config" / "tag-policy.yaml")

    totals, examples = scan_all(DATA_DIR, skip_patterns)
    if not totals:
        print("  no tags found at all — is the data/ checkout populated?")
        return 2

    unknown = sorted(
        ((name, n) for name, n in totals.items() if name not in policy),
        key=lambda kv: -kv[1],
    )

    print(f"\n=== Preflight: tag coverage ===")
    print(f"  data dir:     {DATA_DIR}")
    print(f"  skip:         {', '.join(skip_patterns) or '(none)'}")
    print(f"  tags seen:    {len(totals)} distinct  ({sum(totals.values())} occurrences)")
    print(f"  policy known: {len(totals) - len(unknown)} / {len(totals)}")
    print(f"  unknown:      {len(unknown)}")

    print(f"\n  top 10 tag frequencies:")
    for name, n in totals.most_common(10):
        mark = " (UNKNOWN)" if name not in policy else ""
        print(f"    {name:20} {n:>7}{mark}")

    if not unknown:
        print("\n  ✓ tag-policy.yaml covers every tag in scope.")
        return 0

    print(f"\n  ✗ {len(unknown)} tag(s) missing from policy:\n")
    for name, n in unknown:
        ex = ", ".join(sorted(examples.get(name, set()))[:3])
        print(f"    {name:20} {n:>7}  e.g. {ex}")

    print("\n--- YAML template ---\n")
    print(yaml_template(unknown, examples))
    return 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", action="append", default=list(DEFAULT_SKIP_PATTERNS),
                    help="path substring to skip (repeatable). Default skips "
                         "data/generated and foundry-*.json.")
    args = ap.parse_args()
    sys.exit(run(tuple(args.skip)))


if __name__ == "__main__":
    main()
