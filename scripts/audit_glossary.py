#!/usr/bin/env python3
"""Read-only audit of the FR glossary.

Two reports are emitted:

  CANONICAL DIFF (default for spells / items / creatures)
    - exact matches    : user has it under the canonical 5etools name
    - rename proposals : fuzzy match (case / whitespace differences)
    - orphans          : user has it, 5etools doesn't (typo or homebrew)
    - gaps             : 5etools has it, user doesn't (translation TODO)

  SOURCE BREAKDOWN (every glossary file)
    - human-curated count, llm-translated count
    - llm entries are the review queue: someone should validate / approve.

Run from i18n/:
    .venv/bin/python scripts/audit_glossary.py
    .venv/bin/python scripts/audit_glossary.py --by-source
"""

from __future__ import annotations
import argparse
import json
import re
import sys
from difflib import get_close_matches
from pathlib import Path

from paths import I18N_ROOT, UPSTREAM_ROOT  # noqa: E402
GLOSSARY = I18N_ROOT / "fr" / "glossary"
CANON_DIR = UPSTREAM_ROOT / "data"

from glossary import Glossary  # noqa: E402


def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def load_canonical_names(file_paths: list[Path], array_key: str) -> set[str]:
    names: set[str] = set()
    for p in file_paths:
        try:
            d = json.loads(p.read_text())
        except Exception as e:
            print(f"  skip {p.name}: {e}")
            continue
        for ent in d.get(array_key, []):
            n = ent.get("name")
            if n:
                names.add(n)
    return names


# ----------------- canonical diff (existing behavior) -----------------


def diff(user_keys: dict[str, str], canon_names: set[str], *, fuzzy_cutoff: float = 0.90):
    """`user_keys` maps canonical-name -> translation string."""
    canon_norm = {normalize(n): n for n in canon_names}

    exact, fuzzy, orphan = {}, {}, {}
    for user_key, fr in user_keys.items():
        nk = normalize(user_key)
        if nk in canon_norm:
            canon = canon_norm[nk]
            (exact if canon == user_key else fuzzy)[user_key] = (canon, fr)
        else:
            close = get_close_matches(nk, canon_norm.keys(), n=1, cutoff=fuzzy_cutoff)
            if close:
                fuzzy[user_key] = (canon_norm[close[0]], fr)
            else:
                orphan[user_key] = fr

    covered = set(exact) | {c for _, (c, _) in fuzzy.items()}
    gaps = sorted(canon_names - covered)
    return exact, fuzzy, orphan, gaps


def report(category, exact, fuzzy, orphan, gaps, *, show_orphan_limit=40, show_gap_limit=15):
    bar = "=" * 70
    print(f"\n{bar}\n  {category.upper()}\n{bar}")
    total_user = len(exact) + len(fuzzy) + len(orphan)
    print(f"  user entries:       {total_user}")
    print(f"  exact matches:      {len(exact)}")
    print(f"  rename proposals:   {len(fuzzy)}")
    print(f"  orphans (no match): {len(orphan)}")
    print(f"  gaps (5etools has, user doesn't): {len(gaps)}")

    if fuzzy:
        print(f"\n  --- Rename proposals ({len(fuzzy)}) ---")
        for k in sorted(fuzzy):
            canon, fr = fuzzy[k]
            print(f"    {k!r:50} -> {canon!r:50}  ({fr!r})")

    if orphan:
        print(f"\n  --- Orphans in user glossary ({len(orphan)}) ---")
        for k in sorted(orphan)[:show_orphan_limit]:
            print(f"    {k!r:50} -> {orphan[k]!r}")
        if len(orphan) > show_orphan_limit:
            print(f"    ... and {len(orphan) - show_orphan_limit} more")

    if gaps:
        print(f"\n  --- Gaps (canonical 5etools names not in user glossary, sample) ---")
        for g in gaps[:show_gap_limit]:
            print(f"    {g!r}")
        if len(gaps) > show_gap_limit:
            print(f"    ... and {len(gaps) - show_gap_limit} more")


def translations_from(glossary: Glossary, file: str) -> dict[str, str]:
    """Flat {canonical_name: translation_string} view of a glossary file."""
    return {k: e.translation for k, e in glossary.by_file.get(file, {}).items()}


def canonical_diff(glossary: Glossary) -> None:
    # SPELLS
    spell_files = sorted((CANON_DIR / "spells").glob("spells-*.json")) \
        if (CANON_DIR / "spells").is_dir() else sorted(CANON_DIR.glob("spells-*.json"))
    spell_names = load_canonical_names(spell_files, "spell")
    e, f, o, g = diff(translations_from(glossary, "spells.json"), spell_names)
    report("spells", e, f, o, g)

    # ITEMS
    item_files = [
        CANON_DIR / "items.json",
        CANON_DIR / "items-base.json",
        CANON_DIR / "magicvariants.json",
    ]
    item_names = (
        load_canonical_names(item_files, "item")
        | load_canonical_names(item_files, "baseitem")
        | load_canonical_names(item_files, "itemGroup")
        | load_canonical_names(item_files, "itemTemplate")
        | load_canonical_names(item_files, "magicvariant")
    )
    e, f, o, g = diff(translations_from(glossary, "items.json"), item_names)
    report("items", e, f, o, g)

    # CREATURES
    bestiary_files = sorted((CANON_DIR / "bestiary").glob("bestiary-*.json")) \
        if (CANON_DIR / "bestiary").is_dir() else sorted(CANON_DIR.glob("bestiary-*.json"))
    creature_names = load_canonical_names(bestiary_files, "monster")
    e, f, o, g = diff(translations_from(glossary, "creatures.json"), creature_names)
    report("creatures", e, f, o, g)


# ----------------- source breakdown (the review queue) -----------------


def by_source_report(glossary: Glossary, *, show_llm_limit: int = 20) -> None:
    bar = "=" * 70
    print(f"\n{bar}\n  SOURCE BREAKDOWN — review queue for LLM-translated entries\n{bar}")
    total_h = total_l = total_o = 0
    rows: list[tuple[str, int, int, int, list[str]]] = []
    for file in sorted(glossary.by_file):
        entries = glossary.by_file[file]
        if not entries:
            continue
        h = l = o = 0
        llm_keys: list[str] = []
        for k, e in entries.items():
            if e.source == "human":
                h += 1
            elif e.source == "llm":
                l += 1
                llm_keys.append(k)
            else:
                o += 1
        rows.append((file, h, l, o, llm_keys))
        total_h += h
        total_l += l
        total_o += o

    print(f"  {'file':40} {'human':>7} {'llm':>7} {'other':>7}")
    for file, h, l, o, _ in rows:
        marker = "  ← REVIEW" if l else ""
        print(f"  {file:40} {h:>7} {l:>7} {o:>7}{marker}")
    print(f"  {'TOTAL':40} {total_h:>7} {total_l:>7} {total_o:>7}")

    # List llm entries (the review queue)
    review = [(file, k) for file, _, _, _, ks in rows for k in ks]
    if review:
        print(f"\n  --- LLM-translated review queue ({len(review)} entries) ---")
        for file, k in review[:show_llm_limit]:
            entry = glossary.entry(file, k)
            tag = f"  (model={entry.model})" if entry and entry.model else ""
            print(f"    {file:30} {k!r:30} -> {entry.translation!r}{tag}")
        if len(review) > show_llm_limit:
            print(f"    ... and {len(review) - show_llm_limit} more")
    else:
        print("\n  No LLM-translated entries yet.")


# ----------------- main -----------------


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--by-source", action="store_true",
                    help="Show only the source breakdown report (review queue).")
    ap.add_argument("--no-canonical", action="store_true",
                    help="Skip the canonical-diff report.")
    args = ap.parse_args()

    glossary = Glossary.load(I18N_ROOT, "fr")

    if not args.by_source and not args.no_canonical:
        canonical_diff(glossary)
    by_source_report(glossary)


if __name__ == "__main__":
    main()
