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


# Maps name → set of location strings e.g. {"MM p.28", "VGtM p.11"}
NameMap = dict[str, set[str]]


def _loc(item: dict) -> str | None:
    """Build a 'SRC p.N' location string from an item dict, or None."""
    src = item.get("source", "")
    page = item.get("page")
    if not src:
        return None
    return f"{src} p.{page}" if page else src


def _collect_names(data: dict, *keys: str) -> NameMap:
    """Collect .name → {locations} from data[key][] for each key in keys."""
    result: NameMap = {}
    for key in keys:
        for item in data.get(key) or []:
            name = item.get("name", "").strip()
            if not name or len(name) < 2:
                continue
            loc = _loc(item)
            locs = result.setdefault(name, set())
            if loc:
                locs.add(loc)
    return result


def _glob_names(pattern: str, *keys: str) -> NameMap:
    """Load all files matching pattern, collect names from given array keys."""
    result: NameMap = {}
    for path in sorted(glob.glob(str(DATA / pattern))):
        data = _load(Path(path))
        for name, locs in _collect_names(data, *keys).items():
            result.setdefault(name, set()).update(locs)
    return result


def _merge(a: NameMap, b: NameMap) -> NameMap:
    """Merge two NameMaps, unioning location sets."""
    out = {k: set(v) for k, v in a.items()}
    for k, v in b.items():
        out.setdefault(k, set()).update(v)
    return out


def _write(out_dir: Path, filename: str, names: NameMap) -> None:
    path = out_dir / filename
    existing: dict = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass

    added = 0
    for name in sorted(names, key=str.casefold):
        new_locs = sorted(names[name])
        if name not in existing:
            entry: dict = {"translation": name, "source": "en"}
            if new_locs:
                entry["locations"] = new_locs
            existing[name] = entry
            added += 1
        else:
            # Merge any new locations into the existing entry
            existing_locs = set(existing[name].get("locations") or [])
            merged = existing_locs | set(new_locs)
            if merged:
                existing[name]["locations"] = sorted(merged)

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
    _write(out_dir, "races.json", _collect_names(races_data, "race", "subrace"))

    # ---- Items: base items + magic items + magic variants -----------------

    _write(out_dir, "items.json", _merge(
        _merge(
            _collect_names(_load(DATA / "items.json"), "item"),
            _collect_names(_load(DATA / "items-base.json"), "baseitem"),
        ),
        _collect_names(_load(DATA / "magicvariants.json"), "magicvariant"),
    ))

    # ---- Spells: all source files under data/spells/ ----------------------

    _write(out_dir, "spells.json", _glob_names("spells/spells-*.json", "spell"))

    # ---- Creatures: all bestiary files ------------------------------------

    _write(out_dir, "creatures.json", _glob_names("bestiary/bestiary-*.json", "monster"))

    # ---- Class-based categories (all class-*.json files) ------------------

    class_names: NameMap = {}
    subclass_names: NameMap = {}
    class_feature_names: NameMap = {}
    subclass_feature_names: NameMap = {}

    for path in sorted(glob.glob(str(DATA / "class" / "class-*.json"))):
        data = _load(Path(path))
        class_names = _merge(class_names, _collect_names(data, "class"))
        subclass_names = _merge(subclass_names, _collect_names(data, "subclass"))
        class_feature_names = _merge(class_feature_names, _collect_names(data, "classFeature"))
        subclass_feature_names = _merge(subclass_feature_names, _collect_names(data, "subclassFeature"))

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
