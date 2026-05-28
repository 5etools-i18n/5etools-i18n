"""Tag parser for 5etools `{@tag ...}` strings.

Mirrors the behavior of `js/render.js`:
    - `Renderer.splitByTags`     -> lex_tokens()
    - `Renderer.splitTagByPipe`  -> split_pipes()
The policy YAML drives per-tag categorization (see config/tag-policy.yaml).
"""

from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
import yaml


# ---------- token model ---------------------------------------------------


@dataclass
class TextToken:
    """A run of plain text (no tag)."""
    text: str


@dataclass
class TagToken:
    """A parsed `{@tag ...}` occurrence."""
    name: str            # e.g. "@spell"
    raw_payload: str     # original payload, unsplit (for re-emission)
    slots: list[str]     # payload split on unescaped `|`

    def reassemble(self) -> str:
        return "{" + self.name + (" " + "|".join(self.slots) if self.slots else "") + "}"


Token = TextToken | TagToken


# ---------- lexer ---------------------------------------------------------

# Leading characters that begin a tagged segment. 5etools uses '@' for
# everything we care about; '#' is reserved for a separate mechanism.
_TAG_LEADERS: set[str] = {"@"}


def lex_tokens(s: str) -> list[Token]:
    """Split a string into a flat list of text/tag tokens, depth-aware."""
    out: list[Token] = []
    buf: list[str] = []
    depth = 0
    i, n = 0, len(s)

    def flush_text():
        if buf:
            out.append(TextToken("".join(buf)))
            buf.clear()

    while i < n:
        ch = s[i]
        nxt = s[i + 1] if i + 1 < n else ""

        if ch == "{" and nxt in _TAG_LEADERS and depth == 0:
            # start of a top-level tag
            flush_text()
            tag_start = i
            depth = 1
            i += 1
            while i < n and depth > 0:
                c = s[i]
                if c == "{" and i + 1 < n and s[i + 1] in _TAG_LEADERS:
                    depth += 1
                elif c == "}":
                    depth -= 1
                i += 1
            raw = s[tag_start:i]   # includes surrounding braces
            out.append(_parse_tag(raw))
            continue

        buf.append(ch)
        i += 1

    flush_text()
    return out


def _parse_tag(raw: str) -> TagToken:
    """Parse a `{@tag ...}` raw string into a TagToken."""
    # raw is "{@<name>[ <payload>]}"
    inside = raw[1:-1]
    if " " in inside:
        name, payload = inside.split(" ", 1)
    else:
        name, payload = inside, ""
    return TagToken(name=name, raw_payload=payload, slots=split_pipes(payload))


def split_pipes(payload: str) -> list[str]:
    """Split payload on unescaped `|`, respecting nested `{...}` depth.

    Matches `Renderer._splitByPipeBase("@")` in render.js.
    """
    if not payload:
        return []
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    prev = ""
    i, n = 0, len(payload)
    while i < n:
        ch = payload[i]
        nxt = payload[i + 1] if i + 1 < n else ""
        if ch == "{" and nxt in _TAG_LEADERS:
            depth += 1
            buf.append(ch)
        elif ch == "}" and depth > 0:
            depth -= 1
            buf.append(ch)
        elif ch == "|" and depth == 0 and prev != "\\":
            out.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
        prev = ch
        i += 1
    out.append("".join(buf))
    return out


# ---------- policy --------------------------------------------------------


@dataclass
class TagSpec:
    name: str
    category: str            # "A" | "B" | "C" | "D"
    prose_slots: list[int]
    glossary_file: str | None
    special: bool
    notes: str

    @property
    def is_content_link(self) -> bool: return self.category == "C"
    @property
    def is_mechanical(self) -> bool:   return self.category == "B"


class TagPolicy:
    """Loaded view of config/tag-policy.yaml, with alias resolution and
    default `prose_slots` filled in by category."""

    DEFAULT_PROSE_SLOTS = {"A": [0], "B": [], "C": [2], "D": [0]}

    def __init__(self, specs: dict[str, TagSpec]) -> None:
        self._specs = specs

    @classmethod
    def load(cls, path: Path) -> "TagPolicy":
        data = yaml.safe_load(path.read_text())

        # 1st pass: read every entry verbatim into a dict keyed by tag name
        raw: dict[str, dict] = {}
        for section in ("formatting", "mechanical", "content_links", "labeled_links"):
            for tag_name, body in (data.get(section) or {}).items():
                raw[tag_name] = body or {}

        # 2nd pass: resolve aliases and apply defaults
        specs: dict[str, TagSpec] = {}
        for tag_name, body in raw.items():
            target = body
            if "alias_of" in body:
                src = body["alias_of"]
                if src not in raw:
                    raise ValueError(f"{tag_name} aliases unknown tag {src}")
                target = {**raw[src], **{k: v for k, v in body.items() if k != "alias_of"}}
            cat = target["category"]
            prose = target.get("prose_slots", cls.DEFAULT_PROSE_SLOTS[cat])
            specs[tag_name] = TagSpec(
                name=tag_name,
                category=cat,
                prose_slots=list(prose),
                glossary_file=target.get("glossary_file"),
                special=bool(target.get("special", False)),
                notes=str(target.get("notes", "")),
            )
        return cls(specs)

    def get(self, tag_name: str) -> TagSpec | None:
        return self._specs.get(tag_name)

    def __contains__(self, tag_name: str) -> bool:
        return tag_name in self._specs

    def all_content_link_tags(self) -> Iterator[TagSpec]:
        return (s for s in self._specs.values() if s.category == "C")


# ---------- self-test -----------------------------------------------------

if __name__ == "__main__":
    # Tiny smoke test: parse and reassemble a representative string.
    sample = (
        "On your turn, you can enter a {@b rage} as a bonus action. "
        "You can cast {@spell Fireball|PHB|Boule de Feu}, which deals "
        "{@damage 8d6} fire damage. {@filter Warlock spells|spells|class=Warlock}."
    )
    tokens = lex_tokens(sample)
    for t in tokens:
        if isinstance(t, TagToken):
            print(f"TAG  {t.name!r:12} slots={t.slots}")
        else:
            print(f"TEXT {t.text!r}")
    reassembled = "".join(t.text if isinstance(t, TextToken) else t.reassemble() for t in tokens)
    assert reassembled == sample, "lexer round-trip failed"
    print("\nround-trip OK")
