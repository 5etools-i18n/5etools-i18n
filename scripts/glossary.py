"""Glossary loader.

Schema (see SPEC.md §7):

    {
      "Fireball": {
        "translation": "Boule de feu",
        "source": "human"
      },
      "Bigby's Hand": {
        "translation": "Main de Bigby",
        "source": "llm",
        "model": "claude-sonnet-4-20250514",
        "translated_at": "2026-05-27T08:49:00Z"
      }
    }

For tolerance, a bare string value (e.g. `"Fireball": "Boule de feu"`) is
accepted and normalized to `{"translation": "...", "source": "human"}`.

Two lookup modes:
  - exact (case-insensitive) by canonical key — used for content-link tags.
  - reverse scan — given a prose chunk, return the set of glossary files
    that contain at least one matching key. Used by translate.py to inject
    only the relevant glossary slices into the LLM's system prompt.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import datetime as _dt
import json
import re


@dataclass
class GlossaryEntry:
    translation: str
    source: str = "human"
    model: str | None = None
    translated_at: str | None = None
    upstream_sha: str | None = None
    pipeline_sha: str | None = None
    notes: str | None = None

    @classmethod
    def from_value(cls, v) -> "GlossaryEntry":
        """Accept either a string (legacy shorthand) or an object."""
        if isinstance(v, str):
            return cls(translation=v, source="human")
        if isinstance(v, dict) and "translation" in v:
            return cls(
                translation=v["translation"],
                source=v.get("source", "human"),
                model=v.get("model"),
                translated_at=v.get("translated_at"),
                upstream_sha=v.get("upstream_sha"),
                pipeline_sha=v.get("pipeline_sha"),
                notes=v.get("notes"),
            )
        raise ValueError(f"unrecognized glossary value: {v!r}")

    def to_dict(self) -> dict:
        d: dict = {"translation": self.translation, "source": self.source}
        if self.model:
            d["model"] = self.model
        if self.translated_at:
            d["translated_at"] = self.translated_at
        if self.upstream_sha:
            d["upstream_sha"] = self.upstream_sha
        if self.pipeline_sha:
            d["pipeline_sha"] = self.pipeline_sha
        if self.notes:
            d["notes"] = self.notes
        return d


@dataclass
class Glossary:
    lang: str
    root: Path | None = None    # i18n/ root, for save_dirty()
    # canonical (cased) key -> entry, per file
    by_file: dict[str, dict[str, GlossaryEntry]] = field(default_factory=dict)
    # lowercased key -> (original key, entry), per file
    _by_file_ci: dict[str, dict[str, tuple[str, GlossaryEntry]]] = field(default_factory=dict)
    # lowercased key -> set of files containing it (reverse index for prose scan)
    _key_to_files: dict[str, set[str]] = field(default_factory=dict)
    # files whose in-memory state has unsaved changes
    _dirty: set[str] = field(default_factory=set)
    # multi-word keys, sorted by length desc (longest first), per file —
    # used by prose scan so "Hit Points" matches before "Hit"
    _ranked_keys: dict[str, list[str]] = field(default_factory=dict)

    # ---------------- loading ----------------

    @classmethod
    def load(cls, root: Path, lang: str) -> "Glossary":
        """Load every *.json under <root>/<lang>/glossary/ (top-level + subdirs)."""
        g = cls(lang=lang, root=root)
        base = root / lang / "glossary"
        for path in sorted(base.glob("*.json")):
            g._load_file(path.name, path)
        # Subdirectories (e.g. adventures/lmop/)
        for path in sorted(base.rglob("*.json")):
            if path.parent == base:
                continue
            key = str(path.relative_to(base))
            g._load_file(key, path)
        g._build_indexes()
        return g

    def _load_file(self, key: str, path: Path) -> None:
        try:
            data = json.loads(path.read_text())
        except Exception as e:
            print(f"[glossary] WARN: failed to load {path}: {e}")
            return
        if not isinstance(data, dict):
            return
        entries: dict[str, GlossaryEntry] = {}
        for k, v in data.items():
            try:
                entries[k] = GlossaryEntry.from_value(v)
            except ValueError as e:
                print(f"[glossary] WARN: {path.name}::{k!r} — {e}")
        self.by_file[key] = entries

    def _build_indexes(self) -> None:
        self._by_file_ci.clear()
        self._key_to_files.clear()
        self._ranked_keys.clear()
        for file, entries in self.by_file.items():
            ci = {k.lower(): (k, e) for k, e in entries.items()}
            self._by_file_ci[file] = ci
            for lk in ci:
                self._key_to_files.setdefault(lk, set()).add(file)
                # Cheap English plural: also index `key+s` so prose mentions
                # of "Goblins" trigger creatures.json injection even when the
                # glossary key is singular "Goblin". False positives here cost
                # only a few prompt tokens; misses cost translation quality.
                if lk and not lk.endswith("s"):
                    self._key_to_files.setdefault(lk + "s", set()).add(file)
            self._ranked_keys[file] = sorted(entries.keys(), key=lambda s: -len(s))

    # ---------------- lookups ----------------

    def lookup(self, file: str | None, name: str) -> str | None:
        """Resolve `name` in the given glossary file. Returns translation or None."""
        entry = self.entry(file, name)
        return entry.translation if entry else None

    def entry(self, file: str | None, name: str) -> GlossaryEntry | None:
        """Like `lookup` but returns the full entry with metadata."""
        if not file or file not in self._by_file_ci:
            return None
        hit = self._by_file_ci[file].get(name.lower())
        return hit[1] if hit else None

    def has(self, file: str | None, name: str) -> bool:
        return self.entry(file, name) is not None

    def scan_text(self, text: str) -> set[str]:
        """Return the set of glossary files that contain at least one term
        appearing in `text` (whole-word, case-insensitive).

        Kept for callers that only want file-level fan-in. Prefer
        `scan_text_keyed` for prompt building — it returns the actual
        matched keys, which lets the translator inject a tiny relevant
        slice (a few entries) instead of an entire 500-entry file.
        """
        return set(self.scan_text_keyed(text).keys())

    def scan_text_keyed(self, text: str) -> dict[str, set[str]]:
        """Like `scan_text` but returns `{file -> {canonical_key, ...}}` of
        exactly which glossary entries matched. This lets the translator
        build a system prompt containing only the few terms that actually
        appear in the source string, instead of dumping whole files."""
        if not text or not text.strip():
            return {}
        lowered = text.lower()
        out: dict[str, set[str]] = {}
        for lk, file_set in self._key_to_files.items():
            if not _word_in(lk, lowered):
                continue
            for file in file_set:
                # Map back from the (possibly plural-suffixed) lowercase
                # match to the canonical key actually stored in by_file.
                ci = self._by_file_ci.get(file, {})
                # Try the exact lowercase first, then strip trailing 's'
                # to undo the singular/plural index trick.
                hit = ci.get(lk) or (ci.get(lk[:-1]) if lk.endswith("s") else None)
                if hit:
                    out.setdefault(file, set()).add(hit[0])
        return out

    # ---------------- writeback ----------------

    def add(self, file: str, name: str, translation: str, *,
            source: str = "llm", model: str | None = None,
            upstream_sha: str | None = None, pipeline_sha: str | None = None,
            notes: str | None = None) -> GlossaryEntry:
        """Add (or overwrite) an entry and mark its file dirty for save_dirty()."""
        entry = GlossaryEntry(
            translation=translation,
            source=source,
            model=model,
            translated_at=_dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
                if source != "human" else None,
            upstream_sha=upstream_sha,
            pipeline_sha=pipeline_sha,
            notes=notes,
        )
        self.by_file.setdefault(file, {})[name] = entry
        ci = self._by_file_ci.setdefault(file, {})
        ci[name.lower()] = (name, entry)
        self._key_to_files.setdefault(name.lower(), set()).add(file)
        rk = self._ranked_keys.setdefault(file, [])
        if name not in rk:
            rk.append(name)
            rk.sort(key=lambda s: -len(s))
        self._dirty.add(file)
        return entry

    def save_dirty(self) -> list[str]:
        """Persist every file marked dirty since the last save. Returns list of saved files."""
        if not self.root:
            raise RuntimeError("Glossary has no root; cannot save")
        saved: list[str] = []
        base = self.root / self.lang / "glossary"
        for file in sorted(self._dirty):
            path = base / file
            path.parent.mkdir(parents=True, exist_ok=True)
            d = {k: e.to_dict() for k, e in sorted(self.by_file[file].items())}
            path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
            saved.append(file)
        self._dirty.clear()
        return saved

    # ---------------- reporting ----------------

    def total_entries(self) -> int:
        return sum(len(d) for d in self.by_file.values())

    def source_breakdown(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for entries in self.by_file.values():
            for e in entries.values():
                out[e.source] = out.get(e.source, 0) + 1
        return out

    def summary(self) -> str:
        breakdown = self.source_breakdown()
        head = f"Glossary[{self.lang}] — {self.total_entries()} entries across {len(self.by_file)} files"
        if breakdown:
            head += f"  ({', '.join(f'{k}={v}' for k, v in sorted(breakdown.items()))})"
        lines = [head]
        for k in sorted(self.by_file):
            n = len(self.by_file[k])
            n_llm = sum(1 for e in self.by_file[k].values() if e.source == "llm")
            tag = f"  ({n_llm} llm)" if n_llm else ""
            lines.append(f"  {k:42} {n:>5}{tag}")
        return "\n".join(lines)


# ---------------- word-boundary helpers ----------------

# Whole-word characters for our purposes: letters + digits + apostrophes.
# Glossary keys like "Tasha's Hideous Laughter" must match as a unit.
_BOUNDARY = re.compile(r"[^\w'’\-]")


def _word_in(needle: str, haystack: str) -> bool:
    """Whole-word, case-insensitive containment. `needle` and `haystack`
    are already lowercased by the caller."""
    if needle not in haystack:
        return False
    # Re-find with word boundaries.
    pattern = re.compile(r"(?<![\w'’])" + re.escape(needle) + r"(?![\w'’])", re.IGNORECASE)
    return pattern.search(haystack) is not None


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    g = Glossary.load(root, "fr")
    print(g.summary())
    print()
    for f, n in [("spells.json", "Fireball"), ("items.json", "Greataxe"),
                 ("creatures.json", "Goblin"), ("subclasses.json", "Path of the Berserker")]:
        e = g.entry(f, n)
        print(f"  entry({f!r}, {n!r}) = {e}")
    print()
    sample = "She conjures Fireball and a Greataxe. Goblins fear her."
    print(f"  scan_text({sample!r}) =")
    for f in sorted(g.scan_text(sample)):
        print(f"    -> {f}")
