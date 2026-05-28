"""Segment-based translation pipeline (production module).

Translates a 5etools `{@tag ...}` string by:

  1. Lex it into a tree of typed segments (`encode_string`).
  2. Extract only the visible, translatable leaves as a flat list
     (`to_leaf_payload`) — this is what the LLM sees.
  3. Compose the French string back from the source tree (which is the
     source of truth for structure and lookup keys) plus the LLM's
     translations and the glossary (`compose`).

Why this design:
  * Tags survive byte-identical: the script — not the model — emits every
    lookup key, source code, query arg, and tag boundary.
  * The model only sees plain `{id, text}` pairs — no structural JSON to
    misunderstand. Non-visible and non-translatable nodes are re-inserted
    from the source tree during compose().
  * Nested tags (e.g. `{@i ...}` inside a `displayText`) are just more
    recursion; their visible leaves appear in the flat payload like any other.
  * The model's role for Category-C `key` slots is to flag grammatical
    inflection: when the LLM-returned key differs from the glossary's
    canonical translation, we synthesise a `displayText` for this
    occurrence. When it matches, we emit a bare tag and let the renderer
    localize via the glossary.

Public API:
  * `encode_string(s, policy)`        -> list[dict]
  * `to_leaf_payload(tree)`           -> list[dict]  (flat [{id,text}] for LLM)
  * `compose(src, response, ...)`     -> ComposeResult
  * `validate(src, response)`         -> ValidationReport
  * `UnknownTagError`                 — raised by encoder on unknown tag
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Any

from tag_parser import (
    lex_tokens,
    TextToken,
    TagToken,
    TagPolicy,
    TagSpec,
    split_pipes,
)
from glossary import Glossary


# ====================================================================
#  Exceptions
# ====================================================================


class UnknownTagError(ValueError):
    """An unknown tag reached the encoder. Run preflight and update
    config/tag-policy.yaml before retrying."""


# ====================================================================
#  Encoder
# ====================================================================


@dataclass
class _Counter:
    n: int = 0

    def next(self) -> int:
        v = self.n
        self.n += 1
        return v


def encode_string(s: str, policy: TagPolicy) -> list[dict]:
    """Lex a 5etools string into a list of segment dicts.

    Each segment has a numeric `id` (depth-first, source order), a `type`,
    and either a `value` (leaf) or `inner` (children). Aborts on any
    unknown tag — preflight is supposed to catch those upstream.
    """
    return _tokens_to_segments(lex_tokens(s), policy, _Counter())


def _tokens_to_segments(tokens, policy: TagPolicy, c: _Counter) -> list[dict]:
    out: list[dict] = []
    for t in tokens:
        if isinstance(t, TextToken):
            out.append({"id": c.next(), "type": "text", "text": t.text})
        elif isinstance(t, TagToken):
            out.append(_tag_to_segment(t, policy, c))
    return out


def _tag_to_segment(tag: TagToken, policy: TagPolicy, c: _Counter) -> dict:
    spec = policy.get(tag.name)
    if spec is None:
        raise UnknownTagError(
            f"unknown tag {tag.name!r} (payload={tag.raw_payload!r}). "
            "Run scripts/preflight.py and add to config/tag-policy.yaml."
        )
    seg: dict = {"id": c.next(), "type": "tag", "tagName": tag.name.lstrip("@")}
    cat = spec.category

    if cat == "A":
        # Formatting wrapper — payload is itself a sub-sentence with possible
        # nested tags. Recurse.
        seg["inner"] = _tokens_to_segments(lex_tokens(tag.raw_payload), policy, c)

    elif cat == "B":
        # Mechanical (dice / DC / AC / damage etc.) — opaque, visible for
        # sentence flow, NOT translatable.
        seg["inner"] = [
            {
                "id": c.next(),
                "type": "raw",
                "text": tag.raw_payload,
                "translatable": False,
            }
        ]

    elif cat == "C":
        # Content link: key | source | display | extras
        slots = tag.slots
        has_display = len(slots) > 2 and slots[2].strip() != ""
        inner: list[dict] = []
        if slots:
            inner.append(
                {
                    "id": c.next(),
                    "type": "key",
                    "text": slots[0],
                    # key is visible iff there's no explicit displayText.
                    # translatable=true tells the LLM to provide a French
                    # equivalent (used as inflection signal during compose).
                    "visible": not has_display,
                    "translatable": not has_display,
                }
            )
        if len(slots) > 1:
            inner.append(
                {
                    "id": c.next(),
                    "type": "source",
                    "text": slots[1],
                    "translatable": False,
                    "visible": False,
                }
            )
        if has_display:
            dt_tokens = lex_tokens(slots[2])
            dt_inner = _tokens_to_segments(dt_tokens, policy, c)
            # Flatten single-text display to a leaf for compactness.
            if len(dt_inner) == 1 and dt_inner[0]["type"] == "text":
                inner.append(
                    {
                        "id": c.next(),
                        "type": "display",
                        "text": dt_inner[0]["text"],
                    }
                )
            else:
                inner.append(
                    {
                        "id": c.next(),
                        "type": "display",
                        "inner": dt_inner,
                    }
                )
        for slot in slots[3:]:
            inner.append(
                {
                    "id": c.next(),
                    "type": "extra",
                    "text": slot,
                    "translatable": False,
                    "visible": False,
                }
            )
        seg["inner"] = inner

    elif cat == "D":
        # Labeled link: label | arg | arg | ...
        slots = tag.slots
        inner = []
        if slots:
            inner.append(
                {
                    "id": c.next(),
                    "type": "label",
                    "text": slots[0],
                }
            )
        for slot in slots[1:]:
            inner.append(
                {
                    "id": c.next(),
                    "type": "arg",
                    "text": slot,
                    "translatable": False,
                    "visible": False,
                }
            )
        seg["inner"] = inner

    else:
        raise ValueError(f"tag {tag.name!r}: unknown category {cat!r}")
    return seg


# ====================================================================
#  Response indexing & validation
# ====================================================================


def index_by_id(tree: Any) -> dict[int, dict]:
    """Walk a (possibly nested) segment list and return {id -> node}."""
    out: dict[int, dict] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            sid = node.get("id")
            if isinstance(sid, int):
                out[sid] = node
            inner = node.get("inner")
            if isinstance(inner, list):
                walk(inner)

    walk(tree)
    return out


def to_leaf_payload(tree: list[dict]) -> list[dict]:
    """Return a flat list of {id, text} for every visible, translatable leaf
    that contains at least one word character.

    Pure punctuation / whitespace nodes (e.g. ', ', '.', ', and ') are
    excluded — compose() re-inserts them byte-identical from the source tree,
    and sending them to the LLM only adds noise that causes malformed JSON.

    Non-visible and non-translatable nodes (lookup keys, source codes, dice
    expressions…) are similarly excluded and handled by compose().
    """
    out: list[dict] = []

    def walk(nodes: list[dict]) -> None:
        for node in nodes:
            inner = node.get("inner")
            if isinstance(inner, list):
                walk(inner)
            elif "text" in node:
                visible = node.get("visible", True)
                translatable = node.get("translatable", True)
                if visible and translatable is not False:
                    if _WORD_RE.search(node["text"]):  # skip pure punctuation
                        out.append({"id": node["id"], "text": node["text"]})

    walk(tree)
    return out


@dataclass
class ValidationReport:
    json_parseable: bool = False
    all_ids_present: bool = False
    missing_ids: list[int] = field(default_factory=list)
    non_translatable_modified: list[int] = field(default_factory=list)
    type_mismatches: list[int] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return self.json_parseable and self.all_ids_present and not self.type_mismatches
        # `non_translatable_modified` is informational only — compose
        # always pulls non-translatable values from the source tree.


def validate(source_tree: list[dict], response: Any) -> ValidationReport:
    r = ValidationReport()
    if not isinstance(response, (list, dict)):
        return r
    r.json_parseable = True

    src_idx = index_by_id(source_tree)
    resp_idx = index_by_id(response)
    r.missing_ids = sorted(set(src_idx) - set(resp_idx))
    r.all_ids_present = not r.missing_ids

    for sid in set(src_idx) & set(resp_idx):
        src_seg, resp_seg = src_idx[sid], resp_idx[sid]
        if src_seg.get("translatable") is False and "text" in src_seg:
            if resp_seg.get("text") is not None and resp_seg.get("text") != src_seg.get(
                "text"
            ):
                r.non_translatable_modified.append(sid)
        if (
            "type" in src_seg
            and "type" in resp_seg
            and resp_seg["type"] != src_seg["type"]
        ):
            r.type_mismatches.append(sid)
    return r


# ====================================================================
#  Compose — source tree + LLM response + glossary → final French
# ====================================================================


@dataclass
class GlossaryProposal:
    """A new glossary entry the compose step suggests we persist."""

    file: str  # e.g. "spells.json"
    key: str  # English canonical (e.g. "Fireball")
    translation: str  # French (LLM-proposed)


@dataclass
class ComposeResult:
    text: str
    glossary_proposals: list[GlossaryProposal] = field(default_factory=list)
    bare_tag_count: int = 0
    injected_display_count: int = 0
    explicit_display_count: int = 0


# Casefold + collapse whitespace. Used to decide if the LLM's `key`
# translation "matches" the glossary's canonical translation. Stricter
# than locale-aware equality — but that's the point: we WANT to detect
# inflection variants ("la boule de feu" vs "boule de feu") so we can
# emit them as occurrence-specific displayText.
def _equiv(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    return _norm(a) == _norm(b)


_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub(" ", s.casefold()).strip()


def compose(
    source_tree: list[dict],
    response: Any,
    *,
    policy: TagPolicy,
    glossary: Glossary,
    llm_model: str | None = None,
    upstream_sha: str | None = None,
    pipeline_sha: str | None = None,
) -> ComposeResult:
    """Build the final French string from the source tree and LLM response.

    - Non-translatable slots come from the source tree (byte-identical).
    - Translatable slots come from the LLM response, with fallback to source.
    - Category-C `key` slots trigger the glossary-aware logic:
        * key matches glossary canonical → bare tag (renderer localises)
        * key has no glossary entry      → propose new entry, bare tag
        * key diverges from glossary     → synth occurrence displayText
    """
    resp_idx = index_by_id(response) if isinstance(response, (list, dict)) else {}
    result = ComposeResult(text="")
    parts: list[str] = []
    ctx = _ComposeCtx(
        policy=policy,
        glossary=glossary,
        resp_idx=resp_idx,
        model=llm_model,
        result=result,
        upstream_sha=upstream_sha,
        pipeline_sha=pipeline_sha,
    )
    for seg in source_tree:
        parts.append(_emit(seg, ctx))
    result.text = "".join(parts)
    return result


@dataclass
class _ComposeCtx:
    policy: TagPolicy
    glossary: Glossary
    resp_idx: dict[int, dict]
    model: str | None
    result: ComposeResult
    upstream_sha: str | None = None
    pipeline_sha: str | None = None


def _emit(seg: dict, ctx: _ComposeCtx) -> str:
    stype = seg.get("type")
    if stype == "text":
        return _tr_value(seg, ctx)
    if stype != "tag":
        return _tr_value(seg, ctx)

    tagname = "@" + seg["tagName"]
    spec = ctx.policy.get(tagname)
    inner = seg.get("inner") or []
    cat = spec.category if spec else "A"

    if cat == "A":
        body = "".join(_emit(s, ctx) for s in inner)
        return "{" + tagname + (" " + body if body else "") + "}"

    if cat == "B":
        # Single non-translatable raw payload — emit byte-identical.
        raw = ""
        for s in inner:
            if s.get("type") == "raw":
                raw = s.get("text", "")
                break
        return "{" + tagname + (" " + raw if raw else "") + "}"

    if cat == "C":
        return _emit_content_link(tagname, spec, inner, ctx)

    if cat == "D":
        slots = []
        for s in inner:
            t = s.get("type")
            if t == "label":
                slots.append(_tr_value(s, ctx))
            elif t == "arg":
                slots.append(s.get("text", ""))
            else:
                slots.append(_tr_value(s, ctx))
        while slots and not slots[-1]:
            slots.pop()
        payload = "|".join(slots)
        return "{" + tagname + (" " + payload if payload else "") + "}"

    # shouldn't happen
    return "{" + tagname + "}"


def _emit_content_link(
    tagname: str, spec: TagSpec | None, inner: list[dict], ctx: _ComposeCtx
) -> str:
    key_seg = next((s for s in inner if s.get("type") == "key"), None)
    source_seg = next((s for s in inner if s.get("type") == "source"), None)
    display_seg = next((s for s in inner if s.get("type") == "display"), None)
    extras = [s for s in inner if s.get("type") == "extra"]

    english_key = key_seg.get("text", "") if key_seg else ""
    source_code = source_seg.get("text", "") if source_seg else ""
    glossary_file = spec.glossary_file if spec else None

    # Case 1: source already has an explicit displayText. Translate it
    # (via the LLM tree) and use it as-is. No glossary involvement.
    if display_seg is not None:
        ctx.result.explicit_display_count += 1
        display_text = _emit_display(display_seg, ctx)
        slots = [english_key, source_code, display_text]
        for ex in extras:
            slots.append(ex.get("text", ""))
        return _join_slots(tagname, slots)

    # Case 2: no explicit display. Decide bare vs synthesised.
    llm_key_fr = _llm_value(key_seg, ctx) if key_seg else None
    glossary_fr = (
        ctx.glossary.lookup(glossary_file, english_key) if glossary_file else None
    )

    decision = _decide(english_key, llm_key_fr, glossary_fr)

    if decision == "propose":
        # LLM has a French translation that we don't know yet → save it.
        # Then emit bare tag — renderer will pick up the new entry.
        if glossary_file and llm_key_fr:
            ctx.glossary.add(
                glossary_file,
                english_key,
                llm_key_fr,
                source="llm",
                model=ctx.model,
                upstream_sha=ctx.upstream_sha,
                pipeline_sha=ctx.pipeline_sha,
                notes="auto-filled during translation; review",
            )
            ctx.result.glossary_proposals.append(
                GlossaryProposal(glossary_file, english_key, llm_key_fr)
            )

    if decision == "inject":
        # LLM diverges from glossary → grammatical inflection signal.
        # Synthesise an occurrence-specific displayText.
        ctx.result.injected_display_count += 1
        slots = [english_key, source_code, llm_key_fr or ""]
        for ex in extras:
            slots.append(ex.get("text", ""))
        return _join_slots(tagname, slots)

    # decision in {"bare", "propose"} → emit bare tag.
    ctx.result.bare_tag_count += 1
    slots = [english_key]
    if source_code:
        slots.append(source_code)
    elif extras:
        # need a source-slot placeholder before extras
        slots.append("")
    for ex in extras:
        slots.append(ex.get("text", ""))
    return _join_slots(tagname, slots)


def _emit_display(seg: dict, ctx: _ComposeCtx) -> str:
    """Emit a `display` segment's text, recursing into nested tags."""
    if isinstance(seg.get("inner"), list):
        return "".join(_emit(s, ctx) for s in seg["inner"])
    return _tr_value(seg, ctx)


def _decide(english: str, llm_fr: str | None, glossary_fr: str | None) -> str:
    """Return one of: 'bare', 'propose', 'inject'.

    - 'bare'    : emit `{@tag english|source}` ; renderer localises.
    - 'propose' : save LLM's translation to glossary, emit bare tag.
    - 'inject'  : emit `{@tag english|source|<llm_fr>}` for this occurrence.
    """
    # LLM didn't translate (matches English) or no LLM data → bare.
    if not llm_fr or _equiv(llm_fr, english):
        return "bare"
    # No glossary entry yet → save LLM's translation, then bare.
    if not glossary_fr:
        return "propose"
    # Glossary matches LLM → bare (renderer applies the canonical).
    if _equiv(llm_fr, glossary_fr):
        return "bare"
    # Glossary differs → inflection signal; inject for this occurrence only.
    return "inject"


def _join_slots(tagname: str, slots: list[str]) -> str:
    # Trim trailing empty slots (a tag with `key||display` is awkward, but
    # `key|source|` collapses cleanly to `key|source`).
    while slots and slots[-1] == "":
        slots.pop()
    payload = "|".join(slots)
    return "{" + tagname + (" " + payload if payload else "") + "}"


def _tr_value(seg: dict, ctx: _ComposeCtx) -> str:
    """Pick the translated value for a leaf, falling back to source."""
    sid = seg.get("id")
    if sid in ctx.resp_idx:
        v = ctx.resp_idx[sid].get("text")
        if isinstance(v, str):
            return v
    return seg.get("text", "") or ""


def _llm_value(seg: dict, ctx: _ComposeCtx) -> str | None:
    """Just the LLM-returned value for a segment id, or None if absent."""
    sid = seg.get("id")
    if sid in ctx.resp_idx:
        v = ctx.resp_idx[sid].get("text")
        if isinstance(v, str):
            return v
    return None


# ====================================================================
#  System prompt for the LLM
# ====================================================================

SYSTEM_PROMPT_BATCH = """You translate Dungeons & Dragons 5e text from English to French.

You will receive:
1. An optional GLOSSARY mapping English terms → canonical French translations.
2. A JSON array (JSON_TO_TRANSLATE) containing chunked text to translate.

-------------------------
HARD RULES (MANDATORY)
-------------------------
- Output MUST be a valid JSON array only.
- Output MUST contain the same number of items as input.
- Each item MUST preserve its original "id".
- Only translate the "text" field.
- Do NOT add, remove, merge, or split chunks.
- Do NOT include explanations, markdown, or extra keys.

-------------------------
GLOSSARY RULES
-------------------------
- The glossary gives preferred French translations for specific English terms.
- Use them as the base form, but adapt freely for grammar: plurals, gender
  agreement, articles, verb conjugations are all fine.
  Example: glossary has "saving throw: jet de sauvegarde" →
    "saving throws" → "jets de sauvegarde" is correct.
- Prefer longer glossary matches over shorter ones when both apply.

-------------------------
MECHANICS PRESERVATION
-------------------------
Do NOT translate or alter the following unless explicitly in glossary:
- HP, AC, DC, d20, d12, d10, d8, d6, d4
- ability abbreviations: str, dex, con, int, wis, cha
- game rule terminology (unless glossary specifies otherwise)

-------------------------
SEMANTIC RULE
-------------------------
- Preserve meaning exactly.
- Do NOT paraphrase or simplify rules.
- Do NOT infer missing information.
- Do NOT add narrative content not present in input.

-------------------------
STYLE
-------------------------
- Epic medieval fantasy tone.
- Second person ("vous").

-------------------------
INPUT FORMAT
-------------------------
GLOSSARY:
fireball: boule de feu
saving throw: jet de sauvegarde

JSON_TO_TRANSLATE:
[
  {"id": 0, "text": "The "},
  {"id": 1, "text": "fireball"},
  {"id": 2, "text": " requires a Dexterity saving throw."}
]

-------------------------
EXPECTED OUTPUT
-------------------------
[
  {"id": 0, "text": "La "},
  {"id": 1, "text": "boule de feu"},
  {"id": 2, "text": " nécessite un jet de sauvegarde de Dextérité."}
]
"""


# ====================================================================
#  Helpers
# ====================================================================


def tag_names_in_tree(tree: list[dict]) -> set[str]:
    """Collect every tag name appearing in the tree (with leading @)."""
    found: set[str] = set()

    def walk(n: Any) -> None:
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            if n.get("type") == "tag":
                found.add("@" + n.get("tagName", ""))
            inner = n.get("inner")
            if isinstance(inner, list):
                walk(inner)

    walk(tree)
    return found


_WORD_RE = re.compile(r"\w")


def has_prose(tree: list[dict]) -> bool:
    """Return True if the tree contains at least one text-type node with real
    words (not just punctuation / whitespace between tags).

    When False the string is purely tags + separators — the renderer handles
    localization at display time; no LLM call is needed.
    """

    def walk(nodes: list[dict]) -> bool:
        for node in nodes:
            inner = node.get("inner")
            if isinstance(inner, list):
                if walk(inner):
                    return True
            elif node.get("type") == "text":
                if _WORD_RE.search(node.get("text", "")):
                    return True
        return False

    return walk(tree)
