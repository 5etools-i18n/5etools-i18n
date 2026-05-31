"""Merge Weblate-reviewed PO translations back into JSON glossaries.

Reads PO files from i18n/_po/<lang>/ (or --po-dir) and updates the
corresponding i18n/<lang>/glossary/*.json files in place.

State rules (PO flags → JSON source field):
  #, fuzzy present  → source:"llm"  (still needs human review)
  no fuzzy flag     → source:"human" (reviewed / approved in Weblate)

Conflict policy:
  - If the PO translation differs from JSON, the PO value wins (Weblate
    is the review surface). A line is printed for each override.
  - Entries absent from the PO are not touched.
  - Entries in the PO absent from JSON are inserted.
  - source:"human" in JSON is never downgraded to "llm" by this script
    (human approval is sticky).
  - Importing into 'en' is refused by default (it is the source of truth, not a
    review target); pass --allow-en to override.

Metadata:
  The #. extracted comment, if it is valid JSON, is merged into the entry
  (model, pipeline_sha, translated_at).

Usage:
    python scripts/weblate/from_po.py --lang fr
    python scripts/weblate/from_po.py --lang fr --po-dir /tmp/po/fr
    python scripts/weblate/from_po.py --lang fr --file creatures --file spells
    python scripts/weblate/from_po.py --lang fr --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from paths import I18N_ROOT  # noqa: E402


# ---------------------------------------------------------------------------
# PO parser (stdlib only — no polib dependency)
# ---------------------------------------------------------------------------

def _po_unescape(s: str) -> str:
    """Unescape a PO quoted string value (without surrounding quotes)."""
    return (
        s.replace("\\n", "\n")
         .replace("\\t", "\t")
         .replace('\\"', '"')
         .replace("\\\\", "\\")
    )


def _extract_str(line: str) -> str:
    """Extract the string value from a msgid/msgstr line or a continuation line."""
    line = line.strip()
    if line.startswith('"') and line.endswith('"'):
        return _po_unescape(line[1:-1])
    return ""


class _POEntry:
    __slots__ = ("msgid", "msgstr", "fuzzy", "extracted_comment", "references")

    def __init__(self) -> None:
        self.msgid = ""
        self.msgstr = ""
        self.fuzzy = False
        self.extracted_comment = ""   # #. line(s)
        self.references: list[str] = []  # #: line(s)


def _parse_po(path: Path) -> list[_POEntry]:
    """Parse a PO file and return a list of non-header entries."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"  [error] could not read {path}: {e}", file=sys.stderr)
        return []

    entries: list[_POEntry] = []
    current: _POEntry | None = None
    mode = ""  # "msgid" | "msgstr" | ""

    def _flush():
        nonlocal current
        if current and current.msgid:
            entries.append(current)
        current = None

    for raw_line in text.splitlines():
        line = raw_line.strip()

        # Blank line — end of entry
        if not line:
            _flush()
            mode = ""
            continue

        # Comment lines
        if line.startswith("#"):
            if mode:
                _flush()
                mode = ""
            if current is None:
                current = _POEntry()

            if line.startswith("#,") and "fuzzy" in line:
                current.fuzzy = True
            elif line.startswith("#."):
                current.extracted_comment += line[2:].strip()
            elif line.startswith("#:"):
                current.references.append(line[2:].strip())
            # translator comments (#) and other flags are ignored
            continue

        # msgid / msgstr keywords
        if line.startswith("msgid "):
            if mode == "msgstr":
                _flush()
            if current is None:
                current = _POEntry()
            mode = "msgid"
            current.msgid = _extract_str(line[6:].strip())
            continue

        if line.startswith("msgstr "):
            mode = "msgstr"
            current.msgstr = _extract_str(line[7:].strip())  # type: ignore[union-attr]
            continue

        # Continuation lines (start with ")
        if line.startswith('"') and mode:
            val = _extract_str(line)
            if mode == "msgid":
                current.msgid += val  # type: ignore[union-attr]
            elif mode == "msgstr":
                current.msgstr += val  # type: ignore[union-attr]
            continue

    _flush()

    # Drop the file header (msgid == "")
    return [e for e in entries if e.msgid]


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

Stats = dict  # updated / promoted / inserted / skipped


def _merge(entries: list[_POEntry], json_data: dict, *, dry_run: bool) -> tuple[dict, Stats]:
    stats: Stats = {"updated": 0, "promoted": 0, "inserted": 0, "skipped": 0}
    data = {k: dict(v) for k, v in json_data.items()}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for entry in entries:
        key = entry.msgid
        new_translation = entry.msgstr
        new_src = "llm" if entry.fuzzy else "human"

        # Parse #. metadata if present
        meta: dict = {}
        if entry.extracted_comment:
            try:
                meta = json.loads(entry.extracted_comment)
            except json.JSONDecodeError:
                pass

        existing = data.get(key)
        if existing is None:
            rec: dict = {"translation": new_translation, "source": new_src}
            if new_src == "human":
                rec["translated_at"] = now
            rec.update({k: meta[k] for k in ("model", "pipeline_sha", "translated_at") if k in meta})
            if not dry_run:
                data[key] = rec
            stats["inserted"] += 1
            print(f"    + insert  {key!r:<40}  {new_translation!r}  [{new_src}]")
            continue

        old_translation = existing.get("translation", "")
        old_src = existing.get("source", "en")
        translation_changed = new_translation != old_translation

        # Never downgrade human → llm
        if old_src == "human" and new_src == "llm":
            if translation_changed:
                print(f"    ~ update  {key!r:<40}  keeping source:human, text changed")
                if not dry_run:
                    data[key]["translation"] = new_translation
                    data[key]["translated_at"] = now
                stats["updated"] += 1
            else:
                stats["skipped"] += 1
            continue

        if translation_changed:
            print(f"    ~ update  {key!r:<40}  {old_translation!r} → {new_translation!r}")
            if not dry_run:
                data[key]["translation"] = new_translation
                data[key]["translated_at"] = now
            stats["updated"] += 1
        elif old_src == "llm" and new_src == "human":
            stats["promoted"] += 1
        else:
            stats["skipped"] += 1
            continue

        if new_src == "human" and old_src != "human":
            if not dry_run:
                data[key]["source"] = "human"
                data[key].setdefault("translated_at", now)
            print(f"    ✓ approve {key!r}")

    return data, stats


# ---------------------------------------------------------------------------
# File-level orchestration
# ---------------------------------------------------------------------------

def process_file(po_path: Path, lang_dir: Path, *, dry_run: bool) -> Stats:
    stem = po_path.stem
    json_path = lang_dir / f"{stem}.json"

    entries = _parse_po(po_path)
    if not entries:
        print(f"  {stem:<35}  [skip] empty or unreadable PO")
        return {"updated": 0, "promoted": 0, "inserted": 0, "skipped": 0}

    json_data: dict = {}
    if json_path.exists():
        try:
            json_data = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  [warn] could not load {json_path}: {e}", file=sys.stderr)

    updated_data, stats = _merge(entries, json_data, dry_run=dry_run)

    if not dry_run and any(stats[k] for k in ("updated", "promoted", "inserted")):
        sorted_data = dict(sorted(updated_data.items(), key=lambda x: x[0].casefold()))
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(
            json.dumps(sorted_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    tag = "[dry-run] " if dry_run else ""
    print(
        f"  {stem:<35}  {tag}"
        f"+{stats['inserted']} inserted  "
        f"~{stats['updated']} updated  "
        f"✓{stats['promoted']} promoted  "
        f"={stats['skipped']} unchanged"
    )
    return stats


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lang", required=True, metavar="LANG", help="Target language code (e.g. fr)")
    ap.add_argument(
        "--po-dir",
        metavar="DIR",
        help="Directory containing .po files (default: i18n/_po/<lang>/)",
    )
    ap.add_argument(
        "--file",
        action="append",
        dest="files",
        metavar="STEM",
        help="Only process this stem (repeatable). Default: all .po files in dir.",
    )
    ap.add_argument("--dry-run", action="store_true", help="Preview changes without writing.")
    ap.add_argument(
        "--allow-en",
        action="store_true",
        help="Permit importing into the English source (i18n/en/glossary). "
             "Off by default: en is the source of truth, not a review target.",
    )
    args = ap.parse_args()

    lang = args.lang
    if lang == "en" and not args.allow_en:
        sys.exit(
            "Refusing to import into 'en': it is the bilingual-PO source, not a "
            "review target — importing would flip every source:\"en\" stub to "
            "\"human\". Pass --allow-en only if you really mean to."
        )
    po_dir = Path(args.po_dir) if args.po_dir else I18N_ROOT / "_po" / lang
    lang_dir = I18N_ROOT / lang / "glossary"

    if not po_dir.exists():
        print(f"[error] PO directory not found: {po_dir}", file=sys.stderr)
        sys.exit(1)

    if args.files:
        po_files = [po_dir / f"{s.removesuffix('.po')}.po" for s in args.files]
        po_files = [p for p in po_files if p.exists()]
    else:
        po_files = sorted(po_dir.glob("*.po"))

    if not po_files:
        print(f"No .po files found in {po_dir}", file=sys.stderr)
        sys.exit(1)

    dry_tag = " [DRY RUN]" if args.dry_run else ""
    print(f"\n── {lang}{dry_tag} ──────────────────────────────────────")
    print(f"   PO:   {po_dir}")
    print(f"   JSON: {lang_dir}\n")

    totals: Stats = {"updated": 0, "promoted": 0, "inserted": 0, "skipped": 0}
    for po_path in po_files:
        stats = process_file(po_path, lang_dir, dry_run=args.dry_run)
        for k in totals:
            totals[k] += stats[k]

    print(
        f"\n  total: "
        f"+{totals['inserted']} inserted  "
        f"~{totals['updated']} updated  "
        f"✓{totals['promoted']} promoted  "
        f"={totals['skipped']} unchanged"
    )
    if args.dry_run:
        print("  (no files written — dry run)")
    print("\nDone.")


if __name__ == "__main__":
    main()
