#!/usr/bin/env python3
"""Insert translations from a 2-column CSV into the per-language glossary.

The CSV holds a direct term table -- one column with the **source-language**
value (English, i.e. the glossary key) and one with the **target-language**
value (the translation). This is a far more reliable source than parsing PDFs:
no fingerprints, no OCR, just an exact term mapping.

The script scans every ``i18n/<lang>/glossary/*.json`` file and, for each entry
whose English key matches a CSV source value, fills in or corrects the
``translation``. Matching is exact first, then case-insensitive with smart-quote
and whitespace normalisation. Entries are matched across *all* glossary files,
so you don't need to know which category a term lives in.

Provenance: a curated CSV is authoritative, so every entry the script writes is
stamped ``source: "human"`` (trusted -- excluded from the review queue and not
flagged by the renderer) with a ``notes`` line naming the CSV. Existing
``source: "human"`` entries with a *different* translation are left untouched
unless ``--overwrite-human`` is passed.

Usage
-----
    # Preview (no files written): which entries would change, and how many CSV
    # rows matched nothing in the glossary.
    i18n/.venv/bin/python scripts/insert_translation_from_csv.py \
        --csv terms_fr.csv --lang fr

    # Write the changes:
    ... --csv terms_fr.csv --lang fr --apply

    # CSV with a header row and named columns, semicolon-separated:
    ... --csv terms.csv --lang fr --has-header \
        --source-col English --target-col "Français" --delimiter ';'
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

try:
    from paths import I18N_ROOT  # type: ignore
except Exception:  # pragma: no cover - allow running outside the scripts dir
    I18N_ROOT = Path(__file__).resolve().parent.parent / "i18n"


def _norm(s: str) -> str:
    """Normalise a key for tolerant matching: smart-quotes -> ASCII, collapse
    whitespace, casefold."""
    s = s.replace("\u2019", "'").replace("\u2018", "'")
    s = s.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip().casefold()


def _sniff_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        # fall back to whichever common delimiter appears most on line 1
        first = sample.splitlines()[0] if sample else ""
        return max(",;\t|", key=first.count)


def _resolve_col(spec: str, header: list[str] | None) -> int:
    """Resolve a column spec that is either a 0-based index or a header name."""
    if spec.lstrip("-").isdigit():
        return int(spec)
    if header is None:
        sys.exit(f"Column '{spec}' is a name but the CSV has no header "
                 f"(pass --has-header).")
    norm_header = [_norm(h) for h in header]
    try:
        return norm_header.index(_norm(spec))
    except ValueError:
        sys.exit(f"Column '{spec}' not found in header: {header}")


def load_csv(path: Path, source_col: str, target_col: str,
             delimiter: str | None, has_header: bool) -> dict[str, str]:
    """Return {normalised source value -> target value}. Warns on conflicts."""
    raw = path.read_text(encoding="utf-8-sig")
    if not raw.strip():
        sys.exit(f"CSV is empty: {path}")
    delim = delimiter or _sniff_delimiter(raw[:4096])
    rows = list(csv.reader(raw.splitlines(), delimiter=delim))
    header = None
    if has_header:
        header = rows[0]
        rows = rows[1:]
    si = _resolve_col(source_col, header)
    ti = _resolve_col(target_col, header)

    mapping: dict[str, str] = {}
    conflicts = 0
    for r in rows:
        if len(r) <= max(si, ti):
            continue
        src, tgt = r[si].strip(), r[ti].strip()
        if not src or not tgt:
            continue
        key = _norm(src)
        if key in mapping and mapping[key] != tgt:
            conflicts += 1
            continue  # keep first occurrence
        mapping.setdefault(key, tgt)
    print(f"Loaded {len(mapping)} term(s) from {path.name} "
          f"(delimiter={delim!r}{', header skipped' if has_header else ''})"
          + (f"; {conflicts} conflicting duplicate(s) ignored" if conflicts else ""))
    return mapping


def apply_csv(lang: str, mapping: dict[str, str], csv_name: str,
              overwrite_human: bool, model: str | None,
              apply: bool) -> tuple[int, set[str]]:
    """Update matching glossary entries. Returns (changed, matched_source_keys)."""
    note = f"inserted from CSV: {csv_name}"
    now = datetime.datetime.now().replace(microsecond=0).isoformat()
    gloss_dir = I18N_ROOT / lang / "glossary"
    if not gloss_dir.is_dir():
        sys.exit(f"No glossary dir: {gloss_dir}")

    total_changed = 0
    matched_keys: set[str] = set()
    for path in sorted(gloss_dir.glob("*.json")):
        data = json.loads(path.read_text())
        file_changed = 0
        for key, entry in data.items():
            if not isinstance(entry, dict):
                continue
            target = mapping.get(_norm(key))
            if target is None:
                continue
            matched_keys.add(_norm(key))
            already_human = entry.get("source") == "human"
            if already_human and entry.get("translation") != target and not overwrite_human:
                continue  # keep an existing, differing human translation
            if entry.get("translation") == target and already_human:
                continue  # already exactly this, and already trusted
            file_changed += 1
            if apply:
                entry["translation"] = target
                entry["source"] = "human"  # a curated CSV is authoritative
                entry["translated_at"] = now
                entry["notes"] = note
                entry.pop("pipeline_sha", None)
                if model:
                    entry["model"] = model
                else:
                    entry.pop("model", None)
        if file_changed:
            if apply:
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            print(f"  {path.name}: {file_changed} entr(y/ies) "
                  + ("updated" if apply else "would change"))
            total_changed += file_changed
    return total_changed, matched_keys


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True, type=Path, help="2-column CSV file")
    ap.add_argument("--lang", required=True, help="Target language code (e.g. fr)")
    ap.add_argument("--source-col", default="0",
                    help="Source-value column: 0-based index or header name (default 0)")
    ap.add_argument("--target-col", default="1",
                    help="Target-value column: 0-based index or header name (default 1)")
    ap.add_argument("--delimiter", default=None,
                    help="CSV delimiter (default: auto-sniff , ; tab |)")
    ap.add_argument("--has-header", action="store_true",
                    help="Treat the first CSV row as a header")
    ap.add_argument("--overwrite-human", action="store_true",
                    help="Also overwrite existing source:'human' entries whose "
                         "translation differs from the CSV")
    ap.add_argument("--model", default=None,
                    help="Optional value for the entry 'model' field (default: none)")
    ap.add_argument("--apply", action="store_true",
                    help="Write changes (default: preview only)")
    ap.add_argument("--show-unmatched", type=int, default=0, metavar="N",
                    help="Print up to N CSV source values that matched no entry")
    args = ap.parse_args()

    if not args.csv.exists():
        sys.exit(f"No such file: {args.csv}")

    mapping = load_csv(args.csv, args.source_col, args.target_col,
                       args.delimiter, args.has_header)
    if not mapping:
        sys.exit("No usable rows in the CSV.")

    print(f"\n{'Applying to' if args.apply else 'Preview against'} "
          f"i18n/{args.lang}/glossary (writes source:human; existing differing "
          f"human entries {'OVERWRITTEN' if args.overwrite_human else 'kept'}):")
    changed, matched = apply_csv(args.lang, mapping, args.csv.name,
                                 args.overwrite_human, args.model, args.apply)
    unmatched = sorted(set(mapping) - matched)
    print(f"\n{'Wrote' if args.apply else 'Would change'} {changed} entr(y/ies); "
          f"{len(matched)}/{len(mapping)} CSV term(s) matched a glossary key, "
          f"{len(unmatched)} matched nothing.")
    if args.show_unmatched and unmatched:
        for k in unmatched[:args.show_unmatched]:
            print(f"  (unmatched) {k!r}")
    if not args.apply:
        print("\nRun again with --apply to write these changes.")


if __name__ == "__main__":
    main()
