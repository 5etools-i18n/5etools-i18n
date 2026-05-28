"""Seed i18n/en/glossary/ with every English name found in the 5etools data/.

Scans the upstream data/ directory and writes one JSON file per glossary
category under i18n/en/glossary/. Each entry has the English name as both
key and translation (source: "en"), which serves as the canonical source
file for Weblate (or any other translation tool).

Only adds keys that do NOT already exist in the target file — safe to re-run
after upstream data updates.

Usage:
    python scripts/seed_glossary_en.py [--data DATA_DIR] [--out OUT_DIR]
"""

from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

from paths import REPO_ROOT as ROOT, I18N_ROOT as I18N, UPSTREAM_ROOT  # noqa: E402
DATA = UPSTREAM_ROOT / "data"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  [warn] could not load {path}: {e}")
        return {}


def _collect_names(data: dict, *keys: str) -> list[str]:
    """Collect .name from data[key][] for each key in keys."""
    names: list[str] = []
    for key in keys:
        for item in data.get(key) or []:
            name = item.get("name", "").strip()
            if name and len(name) >= 2:
                names.append(name)
    return names


def _glob_names(pattern: str, *keys: str) -> list[str]:
    """Load all files matching pattern, collect names from given array keys."""
    names: list[str] = []
    for path in sorted(glob.glob(str(DATA / pattern))):
        data = _load(Path(path))
        names.extend(_collect_names(data, *keys))
    return names


def _write(out_dir: Path, filename: str, names: list[str]) -> None:
    path = out_dir / filename
    existing: dict = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass

    added = 0
    for name in sorted(set(names), key=str.casefold):
        if name not in existing:
            existing[name] = {"translation": name, "source": "en"}
            added += 1

    # Re-sort the whole file for stable diffs
    sorted_data = dict(sorted(existing.items(), key=lambda x: x[0].casefold()))
    path.write_text(
        json.dumps(sorted_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    total = len(sorted_data)
    print(f"  {filename:<35}  {total:>5} total  (+{added} new)")


# ---------------------------------------------------------------------------
# Category definitions
# ---------------------------------------------------------------------------

CATEGORIES: list[tuple[str, list[str]]] = []  # [(glossary_file, [names])]


def _seed(data_dir: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    global DATA
    DATA = data_dir

    print(f"\nSeeding from: {DATA}")
    print(f"Output:       {out_dir}\n")

    # ---- Simple single-file categories ------------------------------------

    _write(out_dir, "conditions.json",
           _collect_names(_load(DATA / "conditionsdiseases.json"),
                          "condition", "disease", "status"))

    _write(out_dir, "skills.json",
           _collect_names(_load(DATA / "skills.json"), "skill"))

    _write(out_dir, "actions.json",
           _collect_names(_load(DATA / "actions.json"), "action"))

    _write(out_dir, "senses.json",
           _collect_names(_load(DATA / "senses.json"), "sense"))

    _write(out_dir, "deities.json",
           _collect_names(_load(DATA / "deities.json"), "deity"))

    _write(out_dir, "hazards.json",
           _collect_names(_load(DATA / "trapshazards.json"), "trap", "hazard"))

    _write(out_dir, "objects.json",
           _collect_names(_load(DATA / "objects.json"), "object"))

    _write(out_dir, "variantrules.json",
           _collect_names(_load(DATA / "variantrules.json"), "variantrule"))

    _write(out_dir, "rewards.json",
           _collect_names(_load(DATA / "rewards.json"), "reward"))

    _write(out_dir, "tables.json",
           _collect_names(_load(DATA / "tables.json"), "table"))

    _write(out_dir, "optional_features.json",
           _collect_names(_load(DATA / "optionalfeatures.json"), "optionalfeature"))

    _write(out_dir, "languages.json",
           _collect_names(_load(DATA / "languages.json"), "language"))

    _write(out_dir, "feats.json",
           _collect_names(_load(DATA / "feats.json"), "feat"))

    _write(out_dir, "backgrounds.json",
           _collect_names(_load(DATA / "backgrounds.json"), "background"))

    _write(out_dir, "boons.json",
           _collect_names(_load(DATA / "cultsboons.json"), "boon"))

    # Vehicles: ships, siege engines + their upgrades
    _write(out_dir, "vehicles.json",
           _collect_names(_load(DATA / "vehicles.json"), "vehicle", "vehicleUpgrade"))

    # ---- Races: base races + subraces -------------------------------------

    races_data = _load(DATA / "races.json")
    race_names = _collect_names(races_data, "race", "subrace")
    _write(out_dir, "races.json", race_names)

    # ---- Items: base items + magic items + magic variants -----------------

    item_names = (
        _collect_names(_load(DATA / "items.json"), "item")
        + _collect_names(_load(DATA / "items-base.json"), "baseitem")
        + _collect_names(_load(DATA / "magicvariants.json"), "magicvariant")
    )
    _write(out_dir, "items.json", item_names)

    # ---- Spells: all source files under data/spells/ ----------------------

    spell_names = _glob_names("spells/spells-*.json", "spell")
    _write(out_dir, "spells.json", spell_names)

    # ---- Creatures: all bestiary files ------------------------------------

    creature_names = _glob_names("bestiary/bestiary-*.json", "monster")
    _write(out_dir, "creatures.json", creature_names)

    # ---- Class-based categories (all class-*.json files) ------------------

    class_names: list[str] = []
    subclass_names: list[str] = []
    class_feature_names: list[str] = []
    subclass_feature_names: list[str] = []

    for path in sorted(glob.glob(str(DATA / "class" / "class-*.json"))):
        data = _load(Path(path))
        class_names.extend(_collect_names(data, "class"))
        subclass_names.extend(_collect_names(data, "subclass"))
        class_feature_names.extend(_collect_names(data, "classFeature"))
        subclass_feature_names.extend(_collect_names(data, "subclassFeature"))

    _write(out_dir, "classes.json", class_names)
    _write(out_dir, "subclasses.json", subclass_names)
    _write(out_dir, "class_features.json", class_feature_names)
    _write(out_dir, "subclass_features.json", subclass_feature_names)

    # ---- Adventure-specific glossaries — skip for now (no source data) ----
    # adventures/lmop/ entries are hand-curated; we don't auto-seed them.

    print("\nDone.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data",
        default=str(DATA),
        help="Path to 5etools data/ directory (default: auto-detected from repo root)",
    )
    parser.add_argument(
        "--out",
        default=str(I18N / "en" / "glossary"),
        help="Output directory for English glossary files (default: i18n/en/glossary/)",
    )
    args = parser.parse_args()
    _seed(Path(args.data), Path(args.out))
