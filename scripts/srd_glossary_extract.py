#!/usr/bin/env python3
"""Extract EN -> target-language term mappings from the official SRD 5.2.1 PDFs.

The two SRD PDFs (English + a translation) are *parallel monolingual* documents:
each language sorts its content in its own alphabetical order, so the lists can't
be zipped together by position. This tool aligns them with language-independent
signals:

  * SPELLS (the big win, ~339 entries) are aligned **fully automatically** with a
    structural fingerprint built from each spell's stat block:
        level + school + caster classes + V/S/M components + concentration + range
    (range is normalised to metres so 150 ft == 45 m). School and class names are
    translated back to English via the per-language profile, everything else is
    already language independent. 339/339 align for FR.

  * The RULES-GLOSSARY entries that carry a typed heading -- `Blinded [Condition]`,
    `Search [Action]`, `Cone [Area of Effect]`, `Burning [Hazard]`,
    `Friendly [Attitude]` -- are extracted by type from both files. Cross-language
    pairing inside a type is not structural, so it is done by cognate similarity
    (difflib) plus any explicit overrides in the profile, and anything below the
    confidence threshold is reported for human review rather than guessed silently.

Adding a new language = filling in one `LangProfile` (see `FR` below as the
worked, validated example). Spells then work out of the box; the smaller typed
categories produce high-confidence cognate matches plus a review queue.

The English side can come from the EN SRD PDF (`--en`) or, preferably, the
structured 5etools JSON (`--en-data`): the JSON keys are the canonical 5etools
names that tags reference (e.g. "Melf's Acid Arrow"), whereas the PDF prints SRD
*display* names ("Acid Arrow"). The target language always comes from its PDF.

Usage
-----
    # Recommended: English from 5etools data (canonical keys), French from PDF.
    # Pass both PHB+MM for the full SRD (spells from XPHB, creatures from XMM).
    i18n/.venv/bin/python scripts/srd_glossary_extract.py \
        --en-data --en-source XPHB XMM \
        --target i18n/officials_sources/srd_cc_v5.2.1_fr.pdf \
        --lang fr --apply --add-missing --dry-run

    # Alternative: parse the English SRD PDF instead of the data:
    i18n/.venv/bin/python scripts/srd_glossary_extract.py \
        --en i18n/officials_sources/srd_cc_v5.2.1_en.pdf \
        --target i18n/officials_sources/srd_cc_v5.2.1_fr.pdf \
        --lang fr --out /tmp/srd_fr_map.json

Entries the script creates/corrects are stamped source="script" (+ --model);
source="human" entries are never overwritten.

Requires: pymupdf  (pip install pymupdf)
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:
    from paths import I18N_ROOT  # type: ignore
except Exception:  # pragma: no cover - allow running outside the scripts dir
    I18N_ROOT = Path(__file__).resolve().parent.parent / "i18n"


# --------------------------------------------------------------------------- #
# PDF extraction
# --------------------------------------------------------------------------- #
def extract_pdf_text(path: Path) -> str:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        sys.exit("pymupdf is required: i18n/.venv/bin/pip install pymupdf")
    doc = fitz.open(path)
    return "\n".join(page.get_text() for page in doc)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


# --------------------------------------------------------------------------- #
# Per-language profile
# --------------------------------------------------------------------------- #
@dataclass
class LangProfile:
    """Everything language-specific needed to parse a translated SRD.

    `schools` / `classes` map *localized* names back to canonical English so the
    spell fingerprint is comparable across languages. The regexes describe how the
    spell level/school line and the stat-block field labels look in this language.
    """

    code: str
    # localized -> English
    schools: dict[str, str]
    classes: dict[str, str]
    # regex (with named groups) matching the "<School> <level>" line of a spell.
    # `cantrip_re` matches level-0 spells, `leveled_re` must expose groups
    # 'school' and 'level'.
    cantrip_re: re.Pattern
    leveled_re: re.Pattern
    # stat-block field label prefixes (matched with .startswith on a normalised line)
    label_range: tuple[str, ...]
    label_components: tuple[str, ...]
    label_duration: tuple[str, ...]
    label_casting: tuple[str, ...]
    # range canonicalisation
    range_self: tuple[str, ...]
    range_touch: tuple[str, ...]
    range_sight: tuple[str, ...]
    range_unlimited: tuple[str, ...]
    range_special: tuple[str, ...]
    duration_concentration: str  # substring that marks a concentration duration
    # creature stat-block labels (numbers/dice are language independent).
    # Each is a tuple of accepted variants so one profile can read several
    # editions/layouts (e.g. the abbreviated SRD CC labels and the full-word
    # 2014 Manuel des Monstres labels). Ability labels are matched
    # case-insensitively, and their score may sit on the same line or the next.
    ac_labels: tuple[str, ...] = ("AC",)
    hp_labels: tuple[str, ...] = ("HP",)
    cr_labels: tuple[str, ...] = ("CR",)
    ability_labels: tuple[str, ...] = ("Str", "Dex", "Con", "Int", "Wis", "Cha")
    # typed rules-glossary labels: localized bracket label -> canonical type
    glossary_types: dict[str, str] = field(default_factory=dict)
    # optional explicit non-spell overrides keyed by canonical type:
    #   { "condition": {"Blinded": "Aveuglé", ...}, ... }
    overrides: dict[str, dict[str, str]] = field(default_factory=dict)

    def school_to_en(self, loc: str) -> str | None:
        return self.schools.get(loc)

    def class_to_en(self, loc: str) -> str | None:
        return self.classes.get(loc)


# ---- canonical English profile (the reference side; never translated) ------ #
EN = LangProfile(
    code="en",
    schools={s: s for s in [
        "Abjuration", "Conjuration", "Divination", "Enchantment",
        "Evocation", "Illusion", "Necromancy", "Transmutation"]},
    classes={c: c for c in [
        "Bard", "Cleric", "Druid", "Paladin", "Ranger", "Sorcerer",
        "Warlock", "Wizard"]},
    cantrip_re=re.compile(
        r"^(?P<school>Abjuration|Conjuration|Divination|Enchantment|Evocation|"
        r"Illusion|Necromancy|Transmutation) Cantrip"),
    leveled_re=re.compile(
        r"^Level (?P<level>[0-9]) (?P<school>Abjuration|Conjuration|Divination|"
        r"Enchantment|Evocation|Illusion|Necromancy|Transmutation)"),
    label_range=("Range:",),
    label_components=("Components:",),
    label_duration=("Duration:",),
    label_casting=("Casting Time:",),
    range_self=("self",),
    range_touch=("touch",),
    range_sight=("sight",),
    range_unlimited=("unlimited",),
    range_special=("special",),
    duration_concentration="concentration",
    glossary_types={
        "Condition": "condition", "Action": "action",
        "Area of Effect": "area", "Hazard": "hazard", "Attitude": "attitude"},
)


# ---- French profile (validated end-to-end: 339/339 spells) ----------------- #
FR = LangProfile(
    code="fr",
    schools={
        "Abjuration": "Abjuration", "Invocation": "Conjuration",
        "Divination": "Divination", "Enchantement": "Enchantment",
        "Évocation": "Evocation", "Illusion": "Illusion",
        "Nécromancie": "Necromancy", "Transmutation": "Transmutation"},
    classes={
        "Barde": "Bard", "Clerc": "Cleric", "Druide": "Druid",
        "Ensorceleur": "Sorcerer", "Magicien": "Wizard", "Occultiste": "Warlock",
        "Paladin": "Paladin", "Rôdeur": "Ranger"},
    # cantrips: "<School> mineur(e)"  | leveled: "<School> du <N>e niveau"
    cantrip_re=re.compile(
        r"^(?P<school>Abjuration|Invocation|Divination|Enchantement|Évocation|"
        r"Illusion|Nécromancie|Transmutation) mineure?\b"),
    leveled_re=re.compile(
        r"^(?P<school>Abjuration|Invocation|Divination|Enchantement|Évocation|"
        r"Illusion|Nécromancie|Transmutation) du (?P<level>[0-9]+)(?:er|e) ?niveau"),
    label_range=("Portée",),
    label_components=("Composantes",),
    label_duration=("Durée",),
    label_casting=("Temps d",),  # "Temps d'incantation"
    range_self=("personnelle",),
    range_touch=("contact",),
    range_sight=("vue",),
    range_unlimited=("illimit",),
    range_special=("spécial", "special"),
    duration_concentration="concentration",
    # abbreviated SRD CC labels + full-word 2014 Manuel des Monstres labels
    ac_labels=("CA", "Classe d'armure", "Classe d’armure"),
    hp_labels=("Pv", "PV", "Points de vie"),
    cr_labels=("FP", "Dangerosité", "Facteur de puissance", "Puissance"),
    ability_labels=("For", "Dex", "Con", "Int", "Sag", "Cha"),
    glossary_types={
        "État": "condition", "Action": "action", "Zone d’effet": "area",
        "Zone d'effet": "area", "Danger": "hazard", "Attitude": "attitude"},
    overrides={
        "condition": {
            "Blinded": "Aveuglé", "Charmed": "Charmé", "Deafened": "Assourdi",
            "Exhaustion": "Épuisement", "Frightened": "Effrayé",
            "Grappled": "Agrippé", "Incapacitated": "Neutralisé",
            "Invisible": "Invisible", "Paralyzed": "Paralysé",
            "Petrified": "Pétrifié", "Poisoned": "Empoisonné", "Prone": "À terre",
            "Restrained": "Entravé", "Stunned": "Étourdi",
            "Unconscious": "Inconscient"},
        "action": {
            "Attack": "Attaque", "Dash": "Pointe", "Disengage": "Désengagement",
            "Dodge": "Esquive", "Help": "Soutien", "Hide": "Furtivité",
            "Influence": "Influence", "Magic": "Magie", "Ready": "Intention",
            "Search": "Observation", "Study": "Étude", "Utilize": "Utilisation"},
        "area": {
            "Cone": "Cône", "Cube": "Cube", "Cylinder": "Cylindre",
            "Emanation": "Émanation", "Line": "Ligne", "Sphere": "Sphère"},
        "hazard": {
            "Burning": "Embrasement", "Dehydration": "Déshydratation",
            "Falling": "Chute", "Malnutrition": "Malnutrition",
            "Suffocation": "Asphyxie"},
        "attitude": {
            "Friendly": "Amical", "Hostile": "Hostile",
            "Indifferent": "Indifférent"},
    },
)

PROFILES: dict[str, LangProfile] = {"fr": FR}

# which glossary file each canonical type writes to
TYPE_TO_GLOSSARY = {
    "spell": "spells.json", "creature": "creatures.json",
    "condition": "conditions.json", "action": "actions.json",
    "area": "terminology.json", "hazard": "hazards.json",
    "attitude": "terminology.json",
}


# --------------------------------------------------------------------------- #
# Spell parsing + fingerprint alignment
# --------------------------------------------------------------------------- #
def _range_canon(value: str, prof: LangProfile) -> object:
    v = value.lower().strip()
    for token, prefixes in (
        ("self", prof.range_self), ("touch", prof.range_touch),
        ("sight", prof.range_sight), ("unlimited", prof.range_unlimited),
        ("special", prof.range_special)):
        if any(v.startswith(p) for p in prefixes):
            return token
    if prof.code == "en":
        m = re.search(r"([\d,]+)\s*feet", v)
        if m:
            return round(int(m.group(1).replace(",", "")) * 0.3)
        m = re.search(r"([\d.,]+)\s*mile", v)
        if m:
            return round(float(m.group(1).replace(",", ".")) * 1500)
    else:
        m = re.search(r"([\d ]+)\s*km", v)
        if m:
            return round(float(m.group(1).replace(" ", "").replace(",", ".")) * 1000)
        m = re.search(r"([\d ]+)\s*m", v)
        if m:
            return round(float(m.group(1).replace(" ", "").replace(",", ".")))
    return v[:6]


def _components(line: str) -> frozenset:
    part = line.split(":", 1)[1] if ":" in line else line
    return frozenset(L for L in ("V", "S", "M") if re.search(rf"\b{L}\b", part))


def parse_spells(text: str, prof: LangProfile) -> dict[str, dict]:
    lines = text.split("\n")
    n = len(lines)
    spells: dict[str, dict] = {}
    for i, raw in enumerate(lines):
        line = _norm(raw)
        m = prof.cantrip_re.match(line)
        level = school = None
        if m:
            level, school = 0, prof.school_to_en(m.group("school"))
        else:
            m = prof.leveled_re.match(line)
            if m:
                level = int(m.group("level"))
                school = prof.school_to_en(m.group("school"))
        if school is None:
            continue

        # caster classes (parenthesis may wrap across up to 3 lines)
        joined, j = line, i
        while ")" not in joined and j + 1 < n and j - i < 3:
            j += 1
            joined += " " + _norm(lines[j])
        classes: set[str] = set()
        pm = re.search(r"\(([^)]*)\)", joined)
        if pm:
            for tok in re.split(r"[,/]", pm.group(1)):
                en = prof.class_to_en(tok.strip())
                if en:
                    classes.add(en)

        # spell name = nearest non-empty preceding line
        name, k = None, i - 1
        while k >= 0:
            cand = _norm(lines[k])
            if cand:
                name = cand
                break
            k -= 1

        rng = comps = conc = None
        for d in range(1, 9):
            if i + d >= n:
                break
            fl = _norm(lines[i + d])
            if fl.startswith(prof.label_range):
                rng = _range_canon(fl.split(":", 1)[1] if ":" in fl else fl, prof)
            elif fl.startswith(prof.label_components):
                comps = _components(fl)
            elif fl.startswith(prof.label_duration):
                conc = prof.duration_concentration in fl.lower()
        fp = (level, school, frozenset(classes), comps, conc, rng)
        if name and name not in spells:
            spells[name] = {"fp": fp, "level": level, "school": school,
                            "classes": classes, "rng": rng}
    return spells


def align_fingerprint(en: dict[str, dict], tg: dict[str, dict],
                      passes: list[tuple[str, ...]],
                      tiebreak_fields: list[tuple[str, ...]]
                      ) -> tuple[dict, list, list]:
    """Generic structural aligner shared by spells and creatures.

    `passes` are field-subsets tried from strictest to loosest; a key that is
    unique on both sides is matched. `tiebreak_fields` then resolves leftover
    collisions inside a group by name similarity (greedy best difflib pair, with
    assignment-by-elimination for the final 1:1 remainder).
    """
    def index(d, fields):
        idx = defaultdict(list)
        for name, info in d.items():
            key = tuple(
                frozenset(info[f]) if isinstance(info[f], set) else info[f]
                for f in fields)
            idx[key].append(name)
        return idx

    mapping: dict[str, str] = {}
    rem_en, rem_tg = set(en), set(tg)

    def consume(e, f):
        mapping[e] = f
        rem_en.discard(e)
        rem_tg.discard(f)

    for fields in passes:
        ei = index({k: en[k] for k in rem_en}, fields)
        ti = index({k: tg[k] for k in rem_tg}, fields)
        for key, enames in list(ei.items()):
            tnames = ti.get(key, [])
            if len(enames) == 1 and len(tnames) == 1:
                consume(enames[0], tnames[0])

    for fields in tiebreak_fields:
        ei = index({k: en[k] for k in rem_en}, fields)
        ti = index({k: tg[k] for k in rem_tg}, fields)
        for key, enames in list(ei.items()):
            group_en = [e for e in enames if e in rem_en]
            group_tg = [t for t in ti.get(key, []) if t in rem_tg]
            while group_en and group_tg:
                if len(group_en) == 1 and len(group_tg) == 1:
                    consume(group_en[0], group_tg[0])  # last pair by elimination
                    break
                best = (None, None, -1.0)
                for e in group_en:
                    for t in group_tg:
                        r = difflib.SequenceMatcher(None, e.lower(), t.lower()).ratio()
                        if r > best[2]:
                            best = (e, t, r)
                e, t, _ = best
                consume(e, t)
                group_en.remove(e)
                group_tg.remove(t)
    return mapping, sorted(rem_en), sorted(rem_tg)


SPELL_PASSES = [("fp",), ("level", "school", "classes", "rng"),
                ("level", "school", "classes"), ("level", "school", "rng"),
                ("level", "school")]
SPELL_TIEBREAK = [("level", "school"), ("level",)]


def align_spells(en, tg):
    return align_fingerprint(en, tg, SPELL_PASSES, SPELL_TIEBREAK)


# --------------------------------------------------------------------------- #
# Creature parsing + alignment  (fingerprint = CR + AC + HP + 6 ability scores)
# --------------------------------------------------------------------------- #
def _label_alt(labels: tuple[str, ...]) -> str:
    """Regex alternation of label variants, longest first (so 'Classe d'armure'
    is tried before any short prefix) and regex-escaped."""
    return "|".join(re.escape(l) for l in sorted(labels, key=len, reverse=True))


def _clean_creature_name(raw: str, lang_code: str) -> str | None:
    """Tidy a creature name pulled from a PDF heading; reject non-names.

    Strips leading/trailing noise (page numbers, bullets, stray punctuation),
    converts an ALL-CAPS heading (e.g. the aidedd export's "AARAKOCRA" or
    "DRAGON D'AIRAIN ADULTE") to the glossary's French sentence case, and
    returns None when the text looks like prose / a page number / OCR junk
    rather than a name -- so a noisy scan can't write garbage on --apply.
    """
    s = re.sub(r"^[\W\d_]+", "", raw)          # drop leading numbers/bullets/space
    s = re.sub(r"[\W_]+$", "", s).strip()       # drop trailing punctuation/space
    if not s:
        return None
    letters = sum(c.isalpha() for c in s)
    if not (2 <= len(s) <= 40):
        return None                             # too short, or a wrapped sentence
    if letters < 2 or letters < len(s) * 0.6:
        return None                             # mostly digits/symbols => junk
    if re.search(r"[.:;!?]", s):
        return None                             # sentence punctuation => prose
    alpha = [c for c in s if c.isalpha()]
    if lang_code != "en" and alpha and all(c.isupper() for c in alpha):
        s = s[:1].upper() + s[1:].lower()       # "DRAGON ..." -> "Dragon ..."
    return s


def parse_creatures(text: str, prof: LangProfile) -> dict[str, dict]:
    lines = text.split("\n")
    n = len(lines)
    ac_re = re.compile(rf"^(?:{_label_alt(prof.ac_labels)})\s+(\d+)")
    hp_re = re.compile(rf"^(?:{_label_alt(prof.hp_labels)})\s+(\d+)\s*\(([^)]+)\)")
    cr_re = re.compile(rf"^(?:{_label_alt(prof.cr_labels)})\s+(\S+)")
    # ability label only; the score may follow on the same line or the next one
    ab_res = [re.compile(rf"^{re.escape(lab)}\b", re.IGNORECASE)
              for lab in prof.ability_labels]
    out: dict[str, dict] = {}
    for i, raw in enumerate(lines):
        m = ac_re.match(_norm(raw))
        if not m:
            continue
        ac = int(m.group(1))
        # The creature name is printed twice just above the stat block (page
        # running-header + block title), then the size/type/alignment line
        # (which can itself wrap across 2 lines). Collect the non-empty lines
        # above AC and take the first adjacent duplicate as the name; fall back
        # to the 2nd line up if no duplicate is found.
        above, k = [], i - 1
        while k >= 0 and len(above) < 6:
            c = _norm(lines[k])
            if c:
                above.append(c)
            k -= 1
        if len(above) < 2:
            continue
        name = None
        # 1) adjacent duplicate (running header repeats the block title)
        for p in range(len(above) - 1):
            if above[p] == above[p + 1]:
                name = above[p]
                break
        # 2) else the name sits just above the "Size Type, Alignment" line, which
        #    always contains a comma (and may wrap its alignment onto a 2nd line)
        if name is None:
            for idx, line in enumerate(above):
                if "," in line and idx + 1 < len(above):
                    name = above[idx + 1]
                    break
        if name is None:
            name = above[1]
        name = _clean_creature_name(name, prof.code)
        if name is None:
            continue  # heading was prose / a page number / OCR junk
        hp = hp_dice = cr = None
        abil: dict[int, int] = {}
        for j in range(i, min(i + 45, n)):
            s = _norm(lines[j])
            if hp is None:
                hm = hp_re.match(s)
                if hm:
                    hp = int(hm.group(1))
                    hp_dice = re.sub(r"\s+", "", hm.group(2))
            if cr is None:
                cm = cr_re.match(s)
                if cm:
                    cr = cm.group(1)
            for idx, ab_re in enumerate(ab_res):
                if idx in abil:
                    continue
                am = ab_re.match(s)
                if not am:
                    continue
                # score after the label on this line (SRD: "For 21 +5 ...") ...
                dm = re.search(r"(-?\d+)", s[am.end():])
                if dm is None:
                    # ... or on the next non-empty line (MM: "FOR" / "21 (+5)")
                    for j2 in range(j + 1, min(j + 3, n)):
                        nxt = _norm(lines[j2])
                        if nxt:
                            dm = re.match(r"\(?\s*(-?\d+)", nxt)
                            break
                if dm:
                    abil[idx] = int(dm.group(1))
        if len(abil) < 6 or hp is None:
            continue  # not a real stat block
        abilities = tuple(abil[x] for x in range(6))
        fp = (cr, ac, hp, hp_dice, abilities)
        if name not in out:
            out[name] = {"fp": fp, "cr": cr, "ac": ac, "hp": hp,
                         "abilities": abilities}
    return out


CREATURE_PASSES = [("fp",), ("abilities", "ac", "hp", "cr"),
                   ("abilities", "ac", "hp"), ("abilities", "cr"),
                   ("abilities",)]
CREATURE_TIEBREAK = [("abilities",), ("ac", "hp"), ("cr",)]


def align_creatures(en, tg):
    return align_fingerprint(en, tg, CREATURE_PASSES, CREATURE_TIEBREAK)


# --------------------------------------------------------------------------- #
# English side built from structured 5etools JSON (instead of the EN PDF).
#
# The fingerprints are identical to the PDF-parsed ones, so they align against
# any translated PDF target. Advantages over parsing the EN PDF: the name *is*
# the canonical 5etools glossary key (no PDF display-name reconciliation), there
# is no text-extraction fragility, and the whole corpus is available -- you just
# scope to the book whose stats match the target (XMM creatures / XPHB spells
# for the 2024-rules SRD). Loading *all* books instead would mix 2014 and 2024
# stat lines, inflating fingerprint collisions and risking wrong-edition matches.
# --------------------------------------------------------------------------- #
SCHOOL_CODE = {"A": "Abjuration", "C": "Conjuration", "D": "Divination",
               "E": "Enchantment", "V": "Evocation", "I": "Illusion",
               "N": "Necromancy", "T": "Transmutation"}


def _data_files(data_dir: Path, kind: str, sources: list[str]) -> list[Path]:
    """Prefer the `<kind>-<source>.json` file(s); else scan the whole folder."""
    base = data_dir / kind
    files = [base / f"{kind}-{s.lower()}.json" for s in sources]
    files = [f for f in files if f.exists()]
    return files or sorted(base.glob(f"{kind}-*.json"))


def _range_from_json(rng: object) -> object:
    """Mirror `_range_canon`: feet/miles -> metres, area/self -> 'self', etc."""
    if not isinstance(rng, dict):
        return "special"
    t = rng.get("type")
    dist = rng.get("distance") or {}
    dt = dist.get("type")
    if t in ("radius", "sphere", "cone", "line", "cube", "hemisphere", "cylinder"):
        return "self"  # 5etools models "Self (X-foot ...)" areas as the area type
    if t == "self" or dt == "self":
        return "self"
    if dt == "touch":
        return "touch"
    if dt == "sight":
        return "sight"
    if dt == "unlimited":
        return "unlimited"
    if t == "special" or dt == "special":
        return "special"
    if dt == "feet":
        return round(int(dist.get("amount", 0)) * 0.3)
    if dt == "miles":
        return round(float(dist.get("amount", 0)) * 1500)
    return "special"


def spells_from_data(data_dir: Path, sources: list[str]) -> dict[str, dict]:
    """Build spell fingerprints from 5etools `spells-*.json` for the given book(s)."""
    want = set(sources)
    spell_classes: dict[str, set] = defaultdict(set)
    src_path = data_dir / "spells" / "sources.json"
    if src_path.exists():  # reverse index: book -> spell -> {class:[{name,source}]}
        for _book, names in json.loads(src_path.read_text()).items():
            if not isinstance(names, dict):
                continue
            for nm, info in names.items():
                for c in (info.get("class") or []):
                    if c.get("name") in EN.classes:
                        spell_classes[nm].add(c["name"])
    out: dict[str, dict] = {}
    for f in _data_files(data_dir, "spells", sources):
        for s in json.loads(f.read_text()).get("spell", []):
            if s.get("source") not in want or "level" not in s:
                continue
            school = SCHOOL_CODE.get(s.get("school"))
            name = s.get("name")
            if school is None or not name or name in out:
                continue
            comp = s.get("components") or {}
            comps = frozenset(L for L, k in (("V", "v"), ("S", "s"), ("M", "m"))
                              if comp.get(k))
            conc = any(isinstance(x, dict) and x.get("concentration")
                       for x in (s.get("duration") or []))
            rng = _range_from_json(s.get("range"))
            classes = set(spell_classes.get(name, set()))
            level = int(s["level"])
            out[name] = {"fp": (level, school, frozenset(classes), comps, conc, rng),
                         "level": level, "school": school,
                         "classes": classes, "rng": rng}
    return out


def _first_ac(ac: object) -> int | None:
    if isinstance(ac, list) and ac:
        head = ac[0]
        return head.get("ac") if isinstance(head, dict) else head
    return ac if isinstance(ac, int) else None


def _cr_token(cr: object) -> str | None:
    if isinstance(cr, str):
        return cr
    if isinstance(cr, dict):
        return cr.get("cr")
    if isinstance(cr, (int, float)):
        return str(cr)
    return None


def creatures_from_data(data_dir: Path, sources: list[str]) -> dict[str, dict]:
    """Build creature fingerprints from 5etools `bestiary-*.json` for the given book(s)."""
    want = set(sources)
    out: dict[str, dict] = {}
    for f in _data_files(data_dir, "bestiary", sources):
        for m in json.loads(f.read_text()).get("monster", []):
            if m.get("source") not in want:
                continue
            name = m.get("name")
            if not name or name in out:
                continue
            try:
                abilities = tuple(int(m[a]) for a in
                                  ("str", "dex", "con", "int", "wis", "cha"))
            except (KeyError, TypeError, ValueError):
                continue  # _copy variants / NPCs without inline stats
            ac = _first_ac(m.get("ac"))
            hp = (m.get("hp") or {}).get("average")
            cr = _cr_token(m.get("cr"))
            if ac is None or hp is None or cr is None:
                continue
            hp_dice = re.sub(r"\s+", "", str((m.get("hp") or {}).get("formula", "")))
            out[name] = {"fp": (cr, int(ac), int(hp), hp_dice, abilities),
                         "cr": cr, "ac": int(ac), "hp": int(hp), "abilities": abilities}
    return out


# --------------------------------------------------------------------------- #
# Typed rules-glossary headings (Name [Type])
# --------------------------------------------------------------------------- #
def parse_typed_headings(text: str, label_to_type: dict[str, str]) -> dict[str, list[str]]:
    by_type: dict[str, list[str]] = defaultdict(list)
    for raw in text.split("\n"):
        line = _norm(raw)
        m = re.match(r"^(?P<name>.+?)\s*\[(?P<label>[^\]]+)\]$", line)
        if not m:
            continue
        canonical = label_to_type.get(m.group("label"))
        if canonical:
            by_type[canonical].append(m.group("name").strip())
    return by_type


def cognate_align(en_names: list[str], tg_names: list[str],
                  overrides: dict[str, str], threshold: float = 0.55):
    """Align two same-type lists. Explicit overrides win; otherwise best difflib
    ratio above `threshold`. Returns (matched: {en: (tg, conf)}, review: [...])."""
    matched: dict[str, tuple[str, float]] = {}
    review: list[tuple[str, str | None, float]] = []
    pool = list(tg_names)
    for en in en_names:
        if en in overrides and overrides[en] in tg_names:
            matched[en] = (overrides[en], 1.0)
            if overrides[en] in pool:
                pool.remove(overrides[en])
            continue
        best, best_r = None, 0.0
        for tg in pool:
            r = difflib.SequenceMatcher(None, en.lower(), tg.lower()).ratio()
            if r > best_r:
                best, best_r = tg, r
        if best is not None and best_r >= threshold:
            matched[en] = (best, round(best_r, 2))
            pool.remove(best)
        else:
            review.append((en, best, round(best_r, 2)))
    return matched, review


# --------------------------------------------------------------------------- #
# Glossary writing
# --------------------------------------------------------------------------- #
def apply_to_glossary(lang: str, type_to_pairs: dict[str, dict[str, str]],
                      model: str, dry_run: bool, add_missing: bool) -> tuple[int, int]:
    """Write SRD-derived terms into i18n/<lang>/glossary/*.json.

    Corrections only touch entries whose ``source != "human"``; ``--add-missing``
    inserts absent keys. Every entry the script creates or corrects is stamped
    ``source: "script"``.
    """
    note = "extracted from official SRD 5.2.1"
    now = datetime.datetime.now().replace(microsecond=0).isoformat()
    corrected = added = 0
    by_file: dict[str, dict[str, str]] = defaultdict(dict)
    for ctype, pairs in type_to_pairs.items():
        fname = TYPE_TO_GLOSSARY.get(ctype)
        if fname:
            by_file[fname].update(pairs)
    for fname, pairs in by_file.items():
        path = I18N_ROOT / lang / "glossary" / fname
        if not path.exists():
            print(f"  (skip {fname}: not found)")
            continue
        data = json.loads(path.read_text())
        lower = {k.lower(): k for k in pairs}
        file_corr = file_add = 0
        for key, entry in data.items():
            if not isinstance(entry, dict):
                continue
            official = pairs.get(key) or (
                pairs.get(lower[key.lower()]) if key.lower() in lower else None)
            if official is None or entry.get("source") == "human":
                continue
            if entry.get("translation") == official:
                continue  # already matches the SRD; leave provenance untouched
            file_corr += 1
            if not dry_run:
                entry.update(translation=official, source="script", model=model,
                             translated_at=now, notes=note)
                entry.pop("pipeline_sha", None)
        if add_missing:
            present = {k.lower() for k in data}
            for en_name, official in pairs.items():
                if en_name.lower() in present:
                    continue
                file_add += 1
                if not dry_run:
                    data[en_name] = {"translation": official, "source": "script",
                                     "model": model, "translated_at": now,
                                     "notes": note}
        if (file_corr or file_add) and not dry_run:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        corrected += file_corr
        added += file_add
        print(f"  {fname}: {file_corr} corrected" +
              (f", {file_add} added" if add_missing else ""))
    return corrected, added


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--en", type=Path, help="English SRD PDF (omit when --en-data)")
    ap.add_argument("--en-data", action="store_true",
                    help="Build EN spell/creature fingerprints from 5etools JSON "
                         "instead of the --en PDF (canonical names, full coverage)")
    ap.add_argument("--data-dir", type=Path,
                    default=I18N_ROOT.parent / "5etools-src" / "data",
                    help="5etools data/ dir for --en-data (default: the submodule)")
    ap.add_argument("--en-source", nargs="+", default=["XPHB"],
                    metavar="BOOK",
                    help="5etools book source(s) for the English side, e.g. XPHB "
                         "(Player's Handbook, default) or XMM (Monster Manual). "
                         "Pass one per book; use 'XPHB XMM' to cover the whole SRD "
                         "(PHB spells + MM creatures)")
    ap.add_argument("--target", required=True, type=Path, help="Target-language SRD PDF")
    ap.add_argument("--lang", required=True, help="Target language code (e.g. fr)")
    ap.add_argument("--out", type=Path, help="Write the full mapping JSON here")
    ap.add_argument("--apply", action="store_true",
                    help="Write confident matches into i18n/<lang>/glossary/*.json")
    ap.add_argument("--add-missing", action="store_true",
                    help="Also insert SRD terms absent from the glossary (source:script)")
    ap.add_argument("--dry-run", action="store_true",
                    help="With --apply, report changes without writing files")
    ap.add_argument("--no-creatures", action="store_true",
                    help="Skip the (slower) creature stat-block alignment")
    ap.add_argument("--model", default="claude-opus-4.8",
                    help="Value stored in the 'model' field of written entries")
    ap.add_argument("--threshold", type=float, default=0.55,
                    help="Min difflib ratio to auto-accept a non-spell cognate match")
    args = ap.parse_args()

    prof = PROFILES.get(args.lang)
    if prof is None:
        sys.exit(f"No LangProfile for '{args.lang}'. Add one to PROFILES "
                 f"(copy the FR example). Known: {sorted(PROFILES)}")

    if not args.en_data and args.en is None:
        sys.exit("Provide --en <PDF> or use --en-data (5etools JSON English side).")

    print(f"Extracting {args.lang} text from {args.target} ...")
    tg_text = extract_pdf_text(args.target)

    # English side: structured 5etools JSON, or the EN PDF.
    en_text = None
    if args.en_data:
        print(f"Building EN fingerprints from {args.data_dir} "
              f"(source={'+'.join(args.en_source)}) ...")
        en_spells = spells_from_data(args.data_dir, args.en_source)
        en_cr = ({} if args.no_creatures else
                 creatures_from_data(args.data_dir, args.en_source))
    else:
        print(f"Extracting EN text from {args.en} ...")
        en_text = extract_pdf_text(args.en)
        en_spells = parse_spells(en_text, EN)
        en_cr = {} if args.no_creatures else parse_creatures(en_text, EN)

    type_to_pairs: dict[str, dict[str, str]] = {}

    # --- spells (automatic) ---
    tg_spells = parse_spells(tg_text, prof)
    spell_map, un_en, un_tg = align_spells(en_spells, tg_spells)
    type_to_pairs["spell"] = spell_map
    print(f"\nSPELLS: EN={len(en_spells)} {args.lang}={len(tg_spells)} "
          f"-> {len(spell_map)} aligned")
    if un_en:
        print(f"  unmatched EN ({len(un_en)}): {un_en}")
    if un_tg:
        print(f"  unmatched {args.lang} ({len(un_tg)}): {un_tg}")

    # --- creatures (automatic; fingerprint = CR + AC + HP + 6 ability scores) ---
    if not args.no_creatures:
        tg_cr = parse_creatures(tg_text, prof)
        cr_map, cun_en, cun_tg = align_creatures(en_cr, tg_cr)
        type_to_pairs["creature"] = cr_map
        print(f"\nCREATURES: EN={len(en_cr)} {args.lang}={len(tg_cr)} "
              f"-> {len(cr_map)} aligned")
        if cun_en:
            print(f"  unmatched EN ({len(cun_en)}): {cun_en[:20]}"
                  + (" ..." if len(cun_en) > 20 else ""))
        if cun_tg:
            print(f"  unmatched {args.lang} ({len(cun_tg)}): {cun_tg[:20]}"
                  + (" ..." if len(cun_tg) > 20 else ""))

    # --- typed rules-glossary headings (cognate + overrides) ---
    # In --en-data mode there is no EN PDF, so the English side of these small
    # categories comes from the profile's explicit override keys.
    en_typed = parse_typed_headings(en_text, EN.glossary_types) if en_text else {}
    tg_typed = parse_typed_headings(tg_text, prof.glossary_types)

    review_all: dict[str, list] = {}
    for ctype in sorted(set(en_typed) | set(tg_typed) | set(prof.overrides)):
        overrides = prof.overrides.get(ctype, {})
        en_list = sorted(set(en_typed.get(ctype, [])) | set(overrides))
        tg_list = tg_typed.get(ctype, [])
        matched, review = cognate_align(en_list, tg_list, overrides, args.threshold)
        type_to_pairs[ctype] = {e: t for e, (t, _c) in matched.items()}
        low = [(e, t, c) for e, (t, c) in matched.items() if c < 0.85 and e not in overrides]
        print(f"\n{ctype.upper()}: EN={len(en_list)} {args.lang}={len(tg_list)} "
              f"-> {len(matched)} matched, {len(review)} to review")
        for e, t, c in low:
            print(f"  ~ {e!r} -> {t!r} (conf {c})")
        for e, t, c in review:
            print(f"  ? {e!r} -> best {t!r} (conf {c}) NEEDS REVIEW")
        if review:
            review_all[ctype] = review

    if args.out:
        payload = {
            "lang": args.lang,
            "mappings": type_to_pairs,
            "review": review_all,
        }
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"\nWrote mapping -> {args.out}")

    if args.apply:
        verb = "Would apply" if args.dry_run else "Applying"
        print(f"\n{verb} to i18n/{args.lang}/glossary "
              f"(corrections skip source:human"
              + ("; --add-missing on" if args.add_missing else "") + "):")
        corr, added = apply_to_glossary(args.lang, type_to_pairs, args.model,
                                        dry_run=args.dry_run,
                                        add_missing=args.add_missing)
        tail = f", added {added} new entr(ies)" if args.add_missing else ""
        print(f"{'(dry-run) ' if args.dry_run else ''}{corr} correction(s){tail}.")


if __name__ == "__main__":
    main()
