"""5etools translator — v1.

Reads a 5etools JSON data file, walks every translatable field, and emits a
translated mirror. The translator never touches structural keys or tag
lookup slots; see config/tag-policy.yaml for the per-tag rules.

Usage (run from repo root):
    i18n/.venv/bin/python scripts/translate.py --source data/class/class-barbarian.json
    i18n/.venv/bin/python scripts/translate.py --source <path> --limit 5
    i18n/.venv/bin/python scripts/translate.py --source <path> --dry-run
"""

from __future__ import annotations
import argparse
import dataclasses
import datetime as _dt
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml
import urllib.request

# I18N_ROOT  = .../i18n/
# FORK_ROOT  = .../5etools-src/ (the 5etools-src checkout; parent of data/, js/, etc.)
from paths import I18N_ROOT, FORK_ROOT, REPO_ROOT  # noqa: E402


def _git_sha(repo: Path) -> str | None:
    """Return the short HEAD SHA for a git repo, or None if unavailable."""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo, text=True, stderr=subprocess.DEVNULL
        ).strip() or None
    except Exception:
        return None

from tag_parser import lex_tokens, TagToken, TextToken, TagPolicy, TagSpec  # noqa: E402
from glossary import Glossary  # noqa: E402
import backends  # noqa: E402
import segments as seg_mod  # noqa: E402


# ---------- top-level arrays we know how to translate ---------------------
#
# Maps a 5etools data array key to its set of translatable fields. Other
# keys at the top level (`_meta`, etc.) are preserved verbatim.
TRANSLATABLE_ARRAYS: dict[str, set[str]] = {
    "class": {
        "name",
        "entries",
        "subclassTitle",
        "fluff",
        "startingProficiencies",
        "startingEquipment",
        "multiclassing",
        "classTableGroups",
    },
    "subclass": {"name", "entries", "fluff", "subclassFeatures"},
    "classFeature": {"name", "entries"},
    "subclassFeature": {"name", "entries"},
    "spell": {"name", "entries", "entriesHigherLevel"},
    "monster": {
        "name",
        "entries",
        "trait",
        "action",
        "bonus",
        "reaction",
        "legendary",
        "mythic",
        "spellcasting",
    },
    "item": {"name", "entries", "additionalEntries"},
    "feat": {"name", "entries", "prerequisite"},
    "background": {"name", "entries"},
    "race": {"name", "entries"},
    "optionalfeature": {"name", "entries"},
}


@dataclasses.dataclass
class TranslationStats:
    entries_processed: int = 0
    strings_translated: int = 0
    tags_seen: Counter = dataclasses.field(default_factory=Counter)
    glossary_hits: Counter = dataclasses.field(default_factory=Counter)
    glossary_gaps: Counter = dataclasses.field(default_factory=Counter)
    glossary_autofilled: Counter = dataclasses.field(default_factory=Counter)
    validation_failures: list[str] = dataclasses.field(default_factory=list)


# ---------- prompt building -----------------------------------------------
#
# Architecture (see SPEC):
#   - SYSTEM prompt: byte-identical across every call in a run, so Ollama
#     reuses the KV cache for the ~600-token preamble. Captures language
#     + the fixed segment-protocol instructions, nothing else.
#   - USER prompt: per-call. Carries (a) the glossary slice that applies
#     to this batch and (b) the JSON array of {id, tree} items to translate.
#
# Batching: we send an ARRAY of items per call (one per unique source
# string), packed up to ~BATCH_TOKEN_BUDGET tokens of input. The single-
# string case is just a batch of one.

GLOSSARY_HEADER = "GLOSSARY:\n"


def build_stable_system_prompt(lang_name: str) -> str:
    """Lang-templated base prompt — computed ONCE per run. The rest of the
    per-call payload goes in the user prompt so this string stays byte-
    identical and Ollama can keep its KV state warm across calls."""
    base = seg_mod.SYSTEM_PROMPT_BATCH
    if lang_name and lang_name.lower() != "french":
        base = base.replace("to French", f"to {lang_name}").replace(
            " natural, idiomatic French", f" natural, idiomatic {lang_name}"
        )
    return base


def build_glossary_block(
    requested: dict[str, set[str]],
    glossary: Glossary,
) -> str:
    """Compact glossary slice: per-file, the entries actually referenced
    by the strings in this batch. Empty string if nothing to inject."""
    rows: list[str] = []
    for fname in sorted(requested):
        wanted = requested[fname]
        if not wanted:
            continue
        entries = glossary.by_file.get(fname, {})
        ci = {k.lower(): (k, e) for k, e in entries.items()}
        block: list[str] = []
        for key in sorted(wanted):
            hit = ci.get(key.lower())
            if not hit:
                continue
            k, e = hit
            block.append(f"  {k}: {e.translation}")
        if block:
            rows.extend(block)
    if not rows:
        return ""
    return GLOSSARY_HEADER + "\n".join(rows) + "\n\n"


# Maximum estimated TOKEN size for the JSON-items portion of one LLM call.
# (NOT a count of strings — it's a token budget. Roughly 1 token ≈ 3 chars
# of JSON text, so e.g. 1500 ≈ ~4500 chars ≈ 5-10 short strings OR 1-2
# paragraphs packed into one call.)
#
# We initially packed many strings per LLM call to amortize per-call
# overheads. In practice, on local models (mistral-nemo:12b), grouping
# strings made the failure mode worse: when ONE long paragraph in the
# batch triggers a runaway generation, the entire batch's result is lost.
# The split-on-failure recovery code below catches it, but the net win
# over plain string-by-string is small.
#
# So the current default is 1: every string gets its own LLM call. The
# batching machinery is still in place (just bump this to e.g. 1500 to
# turn packing back on) because:
#   1. The split-on-failure recovery uses the same code path.
#   2. Larger remote models (Anthropic, GPT-4-class) may benefit from
#      batching and we don't want to pay the re-architecture cost again.
BATCH_TOKEN_BUDGET = 1


# ============================================================
#  Translation cache
# ============================================================


class TranslationCache:
    """Persistent translation cache: source_text → {translation, model, date}.

    Default path: i18n/<lang>/_cache/translations.json (committed alongside
    the language's glossary — sharing it saves LLM cost for any string already
    translated by any contributor).

    Format on disk:
        {
          "Fireball": {
            "translation": "Boule de feu",
            "model": "mistral-nemo:12b",
            "translated_at": "2026-05-28T10:41:00Z"
          },
          ...
        }

    Provenance fields let you filter and selectively purge entries later, e.g.:
        jq 'with_entries(select(.value.model == "mistral-nemo:12b"))' fr.json

    Only successful translations are cached (never English fallbacks where
    output == source). Flushed every SAVE_EVERY new entries and at run end.
    """

    def __init__(
        self,
        path: Path,
        model: str | None = None,
        upstream_sha: str | None = None,
        pipeline_sha: str | None = None,
    ) -> None:
        self._path = path
        # {source_text: {"translation": str, "model": str, "translated_at": str, ...}}
        self._data: dict[str, dict] = {}
        self._model = model or "unknown"
        self._upstream_sha = upstream_sha
        self._pipeline_sha = pipeline_sha
        self._dirty = 0
        self._hits = 0
        self._misses = 0
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                # Migrate legacy flat-string format if needed.
                for k, v in raw.items():
                    if isinstance(v, str):
                        self._data[k] = {
                            "translation": v,
                            "model": "unknown",
                            "translated_at": "",
                        }
                    elif isinstance(v, dict):
                        self._data[k] = v
                print(
                    f"[cache] loaded {len(self._data)} entries from {path}", flush=True
                )
            except Exception as e:
                print(
                    f"[cache] could not load {path}: {e} — starting empty", flush=True
                )

    def get(self, text: str) -> str | None:
        """Return the cached translation string, or None on miss."""
        entry = self._data.get(text)
        if entry is not None:
            self._hits += 1
            return entry["translation"]
        self._misses += 1
        return None

    def put(self, source: str, translation: str) -> None:
        """Store a translation with provenance. Skips English fallbacks."""
        if translation == source:
            return
        existing = self._data.get(source)
        if existing and existing.get("translation") == translation:
            return  # already cached with same value
        entry: dict = {
            "translation": translation,
            "model": self._model,
            "translated_at": _dt.datetime.now(_dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        }
        if self._upstream_sha:
            entry["upstream_sha"] = self._upstream_sha
        if self._pipeline_sha:
            entry["pipeline_sha"] = self._pipeline_sha
        self._data[source] = entry
        self._dirty += 1
        self.save()  # flush immediately — crash-safe at the cost of one file write per string

    def save(self) -> None:
        if self._dirty == 0:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self._dirty = 0

    @property
    def hits(self) -> int:
        return self._hits

    @property
    def misses(self) -> int:
        return self._misses


def _estimate_tokens(s: str) -> int:
    """Cheap heuristic: ~3 chars per token for English/French JSON.

    We deliberately overestimate (smaller batches are safer than ctx
    overflow). Real tokens vary by model; this is just a packing guide.
    """
    return max(1, len(s) // 3)


# ---------- field walker (two-pass: collect + substitute) -----------------


def _child_state(key: str, parent: dict, in_tr: bool) -> bool:
    """Resolve the child's in-translatable state from per-key policy."""
    decision = _is_translatable_key(key, parent)
    if decision is None:
        return in_tr  # inherit
    return decision  # explicit yes/no overrides inheritance


def _collect_strings(node: Any, *, in_translatable_field: bool = False) -> list[str]:
    """Pass 1: depth-first walk yielding every translatable string (with
    duplicates — we de-dupe later)."""
    out: list[str] = []

    def walk(n, in_tr):
        if isinstance(n, str):
            if in_tr:
                out.append(n)
        elif isinstance(n, list):
            for item in n:
                walk(item, in_tr)
        elif isinstance(n, dict):
            for k, v in n.items():
                walk(v, _child_state(k, n, in_tr))

    walk(node, in_translatable_field)
    return out


def _substitute_strings(
    node: Any, translations: dict[str, str], *, in_translatable_field: bool = False
) -> Any:
    """Pass 2: rebuild the entry with translated strings substituted in."""
    if isinstance(node, str):
        if in_translatable_field and node in translations:
            return translations[node]
        return node
    if isinstance(node, list):
        return [
            _substitute_strings(
                item, translations, in_translatable_field=in_translatable_field
            )
            for item in node
        ]
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            out[k] = _substitute_strings(
                v,
                translations,
                in_translatable_field=_child_state(k, node, in_translatable_field),
            )
        return out
    return node


# Fields whose VALUE is structural (identifiers, refs, type discriminators,
# CSS classes, ...). Translating these breaks the 5etools renderer (e.g.
# `type: "table"` → `"tableau"` makes the table un-renderable). The walker
# halts at these keys regardless of whether we're already inside an
# `entries:` chain.
NEVER_TRANSLATE_KEYS: frozenset[str] = frozenset(
    {
        "type",
        "source",
        "page",
        "id",
        "hash",
        "level",
        "colStyles",
        "style",
        "color",
        "className",
        "classSource",
        "subclassShortName",
        "subclassSource",
        "subclassFeature",
        "classFeature",
        "feature",
        "appliesTo",
        "category",
        "data",
        "spellSource",
        "spellLevel",
        "school",
        "ENG_KEY",
        "fluff",
        "_meta",  # composite blobs; handled separately
        "additionalSpells",
        "startingProficiencies",  # structural sub-trees
        "filter",
        "loadJSON",
        "loadScript",
    }
)

ALWAYS_TRANSLATE_KEYS: frozenset[str] = frozenset(
    {
        "entries",
        "entriesHigherLevel",
        "items",
        "colLabels",
        "rowLabels",
        "headerEntries",
        "footerEntries",
        "additionalEntries",
        "caption",
        "subclassTitle",
    }
)


def _is_translatable_key(key: str, parent: dict):
    """Decide whether the value at `parent[key]` is prose.

    Returns:
        True  — translate this subtree
        None  — propagate parent's `in_translatable_field`
        False — explicit "do not translate" (overrides inheritance)
    """
    if key in NEVER_TRANSLATE_KEYS:
        return False
    if key in ALWAYS_TRANSLATE_KEYS:
        return True
    # `name` / `shortName` are prose when the parent looks like a content
    # entry (it has `entries`/`type`/feature-list markers). Top-level
    # subclass containers carry `subclassFeatures` next to `name`.
    if key in {"name", "shortName"} and any(
        marker in parent
        for marker in (
            "entries",
            "entry",
            "type",
            "subclassFeatures",
            "classFeatures",
            "className",
            "subclassTitle",
        )
    ):
        return True
    return None  # inherit


# ---------- string translation --------------------------------------------


_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_JSON_FIRST_BLOCK_RE = re.compile(r"(\[.*\]|\{.*\})", re.DOTALL)


def _tolerant_json(text: str) -> Any:
    """Best-effort JSON parse of an LLM response.

    Handles two common model quirks beyond raw valid JSON:
      1. ``` fences around the body.
      2. A bare object `{...}` instead of a one-element array `[{...}]`
         (mistral-small drops the outer brackets when there is only one item).
    """
    if not text:
        return None
    s = text.strip()
    s = _JSON_FENCE_RE.sub("", s)

    def _parse_and_wrap(candidate: str) -> Any:
        try:
            result = json.loads(candidate)
        except Exception:
            return None
        # Wrap bare object in a list so callers always see a list.
        if isinstance(result, dict):
            return [result]
        return result

    out = _parse_and_wrap(s)
    if out is not None:
        return out
    # Fix mismatched outer bracket: model opened `[` but closed with `}`
    if s.startswith("[") and s.endswith("}"):
        out = _parse_and_wrap(s[:-1] + "]")
        if out is not None:
            return out
    m = _JSON_FIRST_BLOCK_RE.search(s)
    if not m:
        return None
    return _parse_and_wrap(m.group(1))


def _has_prose_slot(t: TagToken, policy: TagPolicy) -> bool:
    spec = policy.get(t.name)
    if not spec:
        return False
    return bool(spec.prose_slots) and any(
        ix < len(t.slots) and t.slots[ix].strip() for ix in spec.prose_slots
    )


def _has_translatable_content(text: str, policy: TagPolicy) -> bool:
    """True if the string contains prose or a prose-slot tag worth translating."""
    tokens = lex_tokens(text)
    if any(isinstance(t, TextToken) and t.text.strip() for t in tokens):
        return True
    return any(isinstance(t, TagToken) and _has_prose_slot(t, policy) for t in tokens)


# ---------- sentence splitting --------------------------------------------

# Strings longer than this (chars) are candidates for sentence splitting.
# Below this threshold the overhead of splitting outweighs the benefit.
# ~400 chars ≈ 2-3 sentences, well within a comfortable single LLM call;
# anything longer risks hitting the num_predict cap mid-paragraph.
SENTENCE_SPLIT_THRESHOLD = 400

# Minimum fragment length to keep as a separate translation unit.
# Very short trailing fragments (e.g. "too.") get merged into the previous one.
SENTENCE_MIN_FRAGMENT = 40


def _split_sentences(text: str) -> list[str]:
    """Split a long string at sentence boundaries, never inside a {@tag}.

    Safe split points: `.`, `?`, or `!` followed by a space AND an uppercase
    letter, at brace-depth 0 (i.e. not inside any {@...} tag).

    Returns a list of substrings that concatenate to the original `text`.
    If no suitable split point is found, returns [text].
    """
    # Walk character by character, tracking tag depth.
    depth = 0
    split_after: list[int] = []  # indices of the first char of the NEXT sentence
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "{" and i + 1 < n and text[i + 1] == "@":
            depth += 1
        elif c == "}" and depth > 0:
            depth -= 1
        elif depth == 0 and c in ".?!" and i + 1 < n and text[i + 1] == " ":
            # Look ahead: next non-space should be uppercase (avoids "e.g. the")
            j = i + 2
            while j < n and text[j] == " ":
                j += 1
            if j < n and text[j].isupper():
                split_after.append(i + 2)  # split starts after '. '
        i += 1

    if not split_after:
        return [text]

    parts: list[str] = []
    prev = 0
    for pos in split_after:
        frag = text[prev:pos]
        if frag:
            parts.append(frag)
        prev = pos
    if prev < n:
        parts.append(text[prev:])

    # Merge short trailing fragments into their predecessor.
    merged: list[str] = []
    for p in parts:
        if merged and len(p.strip()) < SENTENCE_MIN_FRAGMENT:
            merged[-1] += p
        else:
            merged.append(p)
    return merged if len(merged) > 1 else [text]


# ---------- batched entry translation -------------------------------------


def translate_entry(
    entry: Any,
    *,
    policy: TagPolicy,
    glossary: Glossary,
    backend: backends.Backend,
    lang_name: str,
    sys_prompt: str,
    stats: TranslationStats,
    cache: TranslationCache | None = None,
    log_dir: Path | None = None,
    max_retries: int = 2,
    upstream_sha: str | None = None,
    pipeline_sha: str | None = None,
) -> Any:
    """Translate ONE entry (e.g. a single classFeature or spell).

    Strategy:
      1. Collect every translatable string in the entry, de-duplicated.
      2. Encode each into a segment tree.
      3. Pack them into one or more batches (token-budgeted).
      4. Send each batch as a SINGLE LLM call; parse the array response.
      5. Compose translated French per string (glossary-aware).
      6. Substitute back into a fresh copy of the entry.
    """
    # 1. Collect
    raw_strings = _collect_strings(entry)
    if not raw_strings:
        return entry
    # de-dupe, preserve first-seen order
    seen: dict[str, None] = {}
    for s in raw_strings:
        if s not in seen:
            seen[s] = None
    uniques = list(seen.keys())

    # 2. Encode (skip non-prose and unknown-tag cases).
    #    Long strings are split at sentence boundaries first; their fragments
    #    are translated independently then joined. `sentence_joins` records
    #    which fragment keys belong to each original long string.
    items: list[tuple[int, str, list[dict]]] = []  # (item_id, text, tree)
    translations: dict[str, str] = {}  # populated below
    sentence_joins: dict[str, list[str]] = {}  # original → [fragment, ...]
    next_id = 0
    for text in uniques:
        if not _has_translatable_content(text, policy):
            translations[text] = text
            continue

        # Priority 1 — glossary exact match (authoritative, always overrides cache).
        lk = text.strip().lower()
        if lk in glossary._key_to_files:
            for _file in glossary._key_to_files[lk]:
                ci = glossary._by_file_ci.get(_file, {})
                hit = ci.get(lk)  # exact match only — no plural fallback
                if hit:
                    translations[text] = hit[1].translation
                    print(
                        f"[glossary-hit] {text!r} → {hit[1].translation!r}", flush=True
                    )
                    break
            if text in translations:
                continue

        # Split long strings into sentence fragments so the model never has to
        # generate a very long JSON output in one call (which causes timeouts).
        fragments = (
            _split_sentences(text) if len(text) > SENTENCE_SPLIT_THRESHOLD else [text]
        )
        if len(fragments) > 1:
            sentence_joins[text] = fragments
            print(
                f"[split] {len(fragments)} sentences from {len(text)}-char string",
                flush=True,
            )

        for frag in fragments:
            # If a fragment was already queued (de-dup across entries),
            # don't encode it twice.
            if frag in translations or any(f[1] == frag for f in items):
                continue
            if not _has_translatable_content(frag, policy):
                translations[frag] = frag
                continue
            # Fragment-level cache check.
            if cache is not None:
                cached = cache.get(frag)
                if cached is not None:
                    translations[frag] = cached
                    print(f"[cache-hit] {frag[:60]!r}", flush=True)
                    continue
            try:
                tree = seg_mod.encode_string(frag, policy)
            except seg_mod.UnknownTagError as e:
                stats.validation_failures.append(f"unknown-tag: {e}")
                translations[frag] = frag
                continue
            for tname in seg_mod.tag_names_in_tree(tree):
                stats.tags_seen[tname] += 1
            # Tags-only: no real prose for the LLM — renderer handles these.
            if not seg_mod.has_prose(tree):
                translations[frag] = frag
                print(f"[tags-only] skipping LLM for {frag!r}", flush=True)
                continue
            items.append((next_id, frag, tree))
            next_id += 1

    if not items:
        # Nothing actually needs translation — just copy.
        return _substitute_strings(entry, translations)

    # 3. Pack into batches under the token budget
    batches: list[list[tuple[int, str, list[dict]]]] = []
    cur: list[tuple[int, str, list[dict]]] = []
    cur_tokens = 0
    for item in items:
        # Approximate this item's contribution to the JSON payload.
        item_tokens = _estimate_tokens(json.dumps(item[2], ensure_ascii=False)) + 12
        if cur and cur_tokens + item_tokens > BATCH_TOKEN_BUDGET:
            batches.append(cur)
            cur = []
            cur_tokens = 0
        cur.append(item)
        cur_tokens += item_tokens
    if cur:
        batches.append(cur)

    # 4. Per batch: build user prompt, call, parse, with split-on-failure.
    for batch in batches:
        translations.update(
            _translate_batch_recursive(
                batch,
                policy=policy,
                glossary=glossary,
                backend=backend,
                sys_prompt=sys_prompt,
                stats=stats,
                log_dir=log_dir,
                max_retries=max_retries,
                upstream_sha=upstream_sha,
                pipeline_sha=pipeline_sha,
            )
        )

    # 5b. Join sentence fragments back into their original strings.
    for original, frags in sentence_joins.items():
        translations[original] = "".join(translations.get(f, f) for f in frags)

    # 5c. Cache successfully-translated fragments only.
    #     Assembled originals are derived values — caching the parts is enough.
    #     Skip English fallbacks (tr == src means the LLM failed for that fragment).
    if cache is not None:
        assembled_originals = set(sentence_joins.keys())
        for src, tr in translations.items():
            if src in assembled_originals:
                continue
            if tr == src:
                continue  # English fallback — don't cache
            cache.put(src, tr)

    # 6. Substitute back
    return _substitute_strings(entry, translations)


def _translate_batch_recursive(
    batch: list[tuple[int, str, list[dict]]],
    *,
    policy: TagPolicy,
    glossary: Glossary,
    backend: backends.Backend,
    sys_prompt: str,
    stats: TranslationStats,
    log_dir: Path | None,
    max_retries: int,
    upstream_sha: str | None = None,
    pipeline_sha: str | None = None,
) -> dict[str, str]:
    """Translate a batch with split-on-failure recovery.

    If the batched call fails wholesale (timeout / all-retries-bad), halve
    the batch and try each half. Recurse down to singletons before giving
    up — so a single problematic string doesn't poison its neighbors.
    """
    result = _translate_batch(
        batch,
        policy=policy,
        glossary=glossary,
        backend=backend,
        sys_prompt=sys_prompt,
        stats=stats,
        log_dir=log_dir,
        max_retries=max_retries,
        upstream_sha=upstream_sha,
        pipeline_sha=pipeline_sha,
    )
    # If the batch succeeded in full, we're done.
    untranslated = [t for (_iid, t, _tr) in batch if result.get(t) == t]
    if len(batch) <= 1 or not untranslated or len(untranslated) < len(batch):
        return result
    # Wholesale failure on a >1-item batch: split and retry.
    mid = len(batch) // 2
    left = _translate_batch_recursive(
        batch[:mid],
        policy=policy,
        glossary=glossary,
        backend=backend,
        sys_prompt=sys_prompt,
        stats=stats,
        log_dir=log_dir,
        max_retries=max_retries,
        upstream_sha=upstream_sha,
        pipeline_sha=pipeline_sha,
    )
    right = _translate_batch_recursive(
        batch[mid:],
        policy=policy,
        glossary=glossary,
        backend=backend,
        sys_prompt=sys_prompt,
        stats=stats,
        log_dir=log_dir,
        max_retries=max_retries,
        upstream_sha=upstream_sha,
        pipeline_sha=pipeline_sha,
    )
    merged = dict(result)
    merged.update(left)
    merged.update(right)
    return merged


def _translate_batch(
    batch: list[tuple[int, str, list[dict]]],
    *,
    policy: TagPolicy,
    glossary: Glossary,
    backend: backends.Backend,
    sys_prompt: str,
    stats: TranslationStats,
    log_dir: Path | None,
    max_retries: int,
    upstream_sha: str | None = None,
    pipeline_sha: str | None = None,
) -> dict[str, str]:
    """Translate ONE batch in a single LLM call. Returns {english -> french}.

    The LLM receives a flat list of {id, text} leaf pairs — no structural JSON.
    Non-visible and non-translatable nodes are re-inserted from the source tree
    during compose(). Segment IDs are local to each tree (start at 0), so
    multi-item batches are dispatched as sequential single-item calls.

    On failure, every input string maps to itself (English fallback).
    """
    # Multi-item batches: dispatch items one by one (segment IDs are not
    # globally unique across trees, so we cannot merge into one payload).
    if len(batch) > 1:
        out: dict[str, str] = {}
        for item in batch:
            out.update(
                _translate_batch(
                    [item],
                    policy=policy,
                    glossary=glossary,
                    backend=backend,
                    sys_prompt=sys_prompt,
                    stats=stats,
                    log_dir=log_dir,
                    max_retries=max_retries,
                    upstream_sha=upstream_sha,
                    pipeline_sha=pipeline_sha,
                )
            )
        return out

    iid, text, src_tree = batch[0]

    # Per-string glossary slice: prose scan + content-link key lookups.
    requested: dict[str, set[str]] = {}
    for node in seg_mod.index_by_id(src_tree).values():
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            for f, keys in glossary.scan_text_keyed(node["text"]).items():
                requested.setdefault(f, set()).update(keys)
    for node in seg_mod.index_by_id(src_tree).values():
        if node.get("type") != "tag":
            continue
        tagname = "@" + node.get("tagName", "")
        spec = policy.get(tagname)
        if not (spec and spec.is_content_link and spec.glossary_file):
            continue
        key_seg = next(
            (s for s in node.get("inner") or [] if s.get("type") == "key"), None
        )
        if not key_seg:
            continue
        ek = key_seg.get("text", "")
        if glossary.has(spec.glossary_file, ek):
            requested.setdefault(spec.glossary_file, set()).add(ek)
            stats.glossary_hits[spec.glossary_file] += 1

    import time as _time

    t_prep0 = _time.monotonic()
    glossary_block = build_glossary_block(requested, glossary)
    # Flat leaf payload — the LLM only sees visible+translatable text nodes.
    leaf_payload = seg_mod.to_leaf_payload(src_tree)
    payload_json = json.dumps(leaf_payload, ensure_ascii=False)
    if glossary_block:
        user_prompt = glossary_block + "JSON_TO_TRANSLATE:\n" + payload_json
    else:
        user_prompt = payload_json
    src_snippet = text[:60].replace("\n", " ")
    t_prep1 = _time.monotonic()
    print(
        f"[timing] prep      {t_prep1-t_prep0:.2f}s  prompt={len(user_prompt)}chars"
        f"  leaves={len(leaf_payload)}  src={src_snippet!r}",
        flush=True,
    )

    # Call with retries.
    parsed: Any = None
    last_raw = ""
    for attempt in range(max_retries + 1):
        print(
            f"[timing] POST →    attempt={attempt}  {_time.strftime('%H:%M:%S')}",
            flush=True,
        )
        t_post0 = _time.monotonic()
        try:
            last_raw = backend.translate(sys_prompt, user_prompt)
        except Exception as e:
            t_post1 = _time.monotonic()
            print(f"[timing] ← ERROR   {t_post1-t_post0:.1f}s  {e}", flush=True)
            stats.validation_failures.append(f"backend-error: {e}")
            break
        t_post1 = _time.monotonic()
        print(
            f"[timing] ← response {t_post1-t_post0:.1f}s  out={len(last_raw)}chars",
            flush=True,
        )
        candidate = _tolerant_json(last_raw)
        if log_dir is not None:
            _log_batch(log_dir, batch, leaf_payload, last_raw, attempt)
        if not isinstance(candidate, list):
            print(
                f"[timing] parse FAIL (not a list, got {type(candidate).__name__})",
                flush=True,
            )
            continue
        val = seg_mod.validate(leaf_payload, candidate)
        if val.is_clean:
            parsed = candidate
            break
        print(
            f"[timing] parse FAIL missing_ids={val.missing_ids}"
            f" type_mismatches={val.type_mismatches}",
            flush=True,
        )

    # Compose: source tree + flat LLM response → final French string.
    t_compose0 = _time.monotonic()
    out_single: dict[str, str] = {}
    if parsed is None:
        snippet = text[:120] + ("..." if len(text) > 120 else "")
        stats.validation_failures.append(
            f"segments: id={iid} all retries failed. SRC={snippet!r}"
        )
        out_single[text] = text
    else:
        result = seg_mod.compose(
            src_tree,
            parsed,
            policy=policy,
            glossary=glossary,
            llm_model=backend.name,
            upstream_sha=upstream_sha,
            pipeline_sha=pipeline_sha,
        )
        for proposal in result.glossary_proposals:
            stats.glossary_autofilled[f"{proposal.file}::{proposal.key}"] += 1
        out_single[text] = result.text
        stats.strings_translated += 1
    t_compose1 = _time.monotonic()
    print(
        f"[timing] compose   {t_compose1-t_compose0:.2f}s",
        flush=True,
    )
    print(f"[out] {out_single}", flush=True)
    return out_single


# ---------- debug logging --------------------------------------------------

_LOG_COUNTER = {"n": 0}


def _log_batch(
    log_dir: Path,
    batch: list[tuple[int, str, list[dict]]],
    leaf_payload: list[dict],
    raw: str,
    attempt: int,
) -> None:
    """Persist one LLM exchange for debugging."""
    _LOG_COUNTER["n"] += 1
    n = _LOG_COUNTER["n"]
    path = log_dir / f"batch_{n:05d}_retry_{attempt}.json"
    try:
        path.write_text(
            json.dumps(
                {
                    "batch_size": len(batch),
                    "sources": [text for (_, text, _) in batch],
                    "leaf_payload": leaf_payload,
                    "raw_out": raw,
                    "attempt": attempt,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    except Exception:
        pass


# ---------- source loading ------------------------------------------------


def load_source(source: str) -> dict:
    """Accept either a local path, a 5etools relative path, or an http(s) URL.

    Resolution order for non-absolute, non-URL paths:
      1. <FORK_ROOT>/<source>   — the 5etools-src checkout we live inside
      2. <I18N_ROOT>/<source>   — files local to this i18n/ tree
                                   (e.g. _compare/_input/cleric-mini.json)
      3. fall back to fetching from GitHub raw
    """
    if source.startswith(("http://", "https://")):
        with urllib.request.urlopen(source) as r:
            return json.loads(r.read())
    p = Path(source)
    if p.is_absolute() and p.exists():
        return json.loads(p.read_text())
    for base in (FORK_ROOT, I18N_ROOT):
        local = base / source
        if local.exists():
            return json.loads(local.read_text())
    url = (
        f"https://raw.githubusercontent.com/5etools-mirror-3/5etools-src/main/{source}"
    )
    print(f"[source] fetching {url}")
    with urllib.request.urlopen(url) as r:
        return json.loads(r.read())


# ---------- main ----------------------------------------------------------


LANG_NAMES = {"fr": "French", "de": "German", "es": "Spanish", "pt": "Portuguese"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--source", required=True, help="5etools file path (local or repo-relative)"
    )
    ap.add_argument("--out", help="output JSON path; defaults to i18n/<lang>/<source>")
    ap.add_argument(
        "--limit", type=int, help="translate only the first N entries of each array"
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="parse + walk only; do not call the backend",
    )
    ap.add_argument("--config", default="config/config.yml")
    ap.add_argument("--policy", default="config/tag-policy.yaml")
    ap.add_argument(
        "--lang", help="override target_language from config (e.g. fr, de, es)"
    )
    ap.add_argument(
        "--model",
        help="override translator.model (e.g. mistral-small:24b). "
        "Useful for the compare-models harness.",
    )
    ap.add_argument(
        "--backend", help="override translator.backend (stub|ollama|anthropic)."
    )
    ap.add_argument(
        "--no-glossary-save",
        action="store_true",
        help="do not persist LLM-autofilled glossary entries. Recommended "
        "during model comparisons so different models don't pollute "
        "each other's evaluation.",
    )
    ap.add_argument(
        "--report-json", help="also write the stats report as JSON to this path."
    )
    ap.add_argument(
        "--skip-preflight",
        action="store_true",
        help="skip the unknown-tag preflight check.",
    )
    ap.add_argument(
        "--log-dir",
        help="if set, every LLM exchange is dumped "
        "here (one JSON per call). Useful for "
        "debugging malformed-JSON cases.",
    )
    ap.add_argument(
        "--max-retries",
        type=int,
        default=2,
        help="max retries when the LLM returns malformed or "
        "structurally-invalid JSON (default 2).",
    )
    ap.add_argument(
        "--call-timeout",
        type=int,
        help="per-call HTTP timeout in seconds (Ollama). Default "
        "comes from the backend (180s). Fails fast on stalls.",
    )
    ap.add_argument(
        "--no-cache",
        action="store_true",
        help="disable the translation cache (useful for benchmarking or "
        "forcing a fresh retranslation of every string).",
    )
    ap.add_argument(
        "--cache-file",
        help="path to the translation cache JSON file. Default: "
        "i18n/_cache/<lang>.json (created automatically, git-ignored).",
    )
    args = ap.parse_args()

    # Preflight: refuse to start if the policy has unknown tags.
    if not args.skip_preflight:
        import preflight

        code = preflight.run(preflight.DEFAULT_SKIP_PATTERNS)
        if code != 0:
            print(
                "\n[translate] preflight failed — aborting. "
                "Fix the YAML or pass --skip-preflight to bypass.",
                file=sys.stderr,
            )
            sys.exit(code)

    config = yaml.safe_load((I18N_ROOT / args.config).read_text())
    lang = args.lang or config["target_language"]
    lang_name = LANG_NAMES.get(lang, lang)
    policy = TagPolicy.load(I18N_ROOT / args.policy)
    glossary = Glossary.load(I18N_ROOT, lang)

    # Per-language config resolution + CLI overrides.
    translator_cfg = backends.resolve_translator(config, lang)
    if args.backend:
        translator_cfg["backend"] = args.backend
    if args.model:
        translator_cfg["model"] = args.model
    if args.call_timeout:
        translator_cfg["call_timeout"] = args.call_timeout

    backend = backends.StubBackend() if args.dry_run else backends.build(translator_cfg)
    print(
        f"[translate] lang={lang} backend={translator_cfg.get('backend')} "
        f"model={translator_cfg.get('model','-')}",
        file=sys.stderr,
    )

    log_dir: Path | None = None
    if args.log_dir:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        log_dir = (
            Path(args.log_dir)
            / f"{stamp}_{(translator_cfg.get('model') or 'unknown').replace(':','_').replace('/','_')}"
        )
        log_dir.mkdir(parents=True, exist_ok=True)
        print(f"[translate] LLM exchange log: {log_dir}", file=sys.stderr)

    # Build the stable system prompt ONCE — Ollama keeps its KV state
    # warm so subsequent calls only pay for the user-prompt tokens.
    sys_prompt = build_stable_system_prompt(lang_name)

    data = load_source(args.source)
    stats = TranslationStats()
    out: dict = {}

    # Compute provenance SHAs once — stored in cache entries and glossary auto-fills.
    upstream_sha = _git_sha(FORK_ROOT)
    pipeline_sha = _git_sha(REPO_ROOT)

    # Translation cache — keyed by source text, persisted across runs.
    cache: TranslationCache | None = None
    if not args.no_cache:
        if args.cache_file:
            cache_path = Path(args.cache_file)
        else:
            cache_path = I18N_ROOT / lang / "_cache" / "translations.json"
        cache = TranslationCache(
            cache_path,
            model=translator_cfg.get("model"),
            upstream_sha=upstream_sha,
            pipeline_sha=pipeline_sha,
        )

    import time

    t_start = time.monotonic()
    for key, value in data.items():
        if key in TRANSLATABLE_ARRAYS and isinstance(value, list):
            out_list: list = []
            for i, ent in enumerate(value):
                if args.limit is not None and i >= args.limit:
                    out_list.append(ent)
                    continue
                entry_name = (
                    ent.get("name", f"#{i}") if isinstance(ent, dict) else f"#{i}"
                )
                print(
                    f"\n[entry] {key}[{i}] {entry_name!r}  {time.strftime('%H:%M:%S')}",
                    flush=True,
                )
                t_entry0 = time.monotonic()
                out_ent = translate_entry(
                    ent,
                    policy=policy,
                    glossary=glossary,
                    backend=backend,
                    lang_name=lang_name,
                    sys_prompt=sys_prompt,
                    stats=stats,
                    cache=cache,
                    log_dir=log_dir,
                    max_retries=args.max_retries,
                    upstream_sha=upstream_sha,
                    pipeline_sha=pipeline_sha,
                )
                print(f"[entry] done  {time.monotonic()-t_entry0:.1f}s", flush=True)
                stats.entries_processed += 1
                out_list.append(out_ent)
            out[key] = out_list
        else:
            out[key] = value
    elapsed_s = time.monotonic() - t_start

    # Flush any remaining cached entries to disk.
    if cache is not None:
        cache.save()
        if cache.hits or cache.misses:
            print(
                f"\n[cache] hits={cache.hits}  misses={cache.misses}  "
                f"saved to {cache._path}"
            )

    # Default output: i18n/<lang>/<source>, where args.source is a 5etools
    # repo-relative path (e.g. "data/class/class-barbarian.json").
    # When no explicit --out is given, embed the model name in the filename
    # so different model runs don't overwrite each other:
    #   class-barbarian.json  →  class-barbarian_mistral-nemo_12b.json
    if args.out:
        out_path = Path(args.out)
    else:
        model_slug = (
            (translator_cfg.get("model") or "").replace(":", "_").replace("/", "_")
        )
        src_path = Path(args.source)
        if model_slug:
            out_name = f"{src_path.stem}_{model_slug}{src_path.suffix}"
        else:
            out_name = src_path.name
        out_path = I18N_ROOT / lang / src_path.with_name(out_name)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")

    # Persist any LLM-translated glossary additions back to disk so that
    # the next run benefits from the new entries — unless disabled (e.g.
    # for model comparisons where we don't want cross-contamination).
    if not args.no_glossary_save:
        saved = glossary.save_dirty()
        if saved:
            print(
                f"\n[glossary] saved {len(saved)} updated file(s): {', '.join(saved)}"
            )
    else:
        print(
            "[glossary] --no-glossary-save: autofilled entries will NOT be persisted."
        )

    print_report(
        stats, out_path, elapsed_s=elapsed_s, model=translator_cfg.get("model")
    )
    if args.report_json:
        rp = Path(args.report_json)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(
            json.dumps(
                {
                    "model": translator_cfg.get("model"),
                    "backend": translator_cfg.get("backend"),
                    "lang": lang,
                    "source": args.source,
                    "out": str(out_path),
                    "elapsed_s": round(elapsed_s, 2),
                    "entries_processed": stats.entries_processed,
                    "strings_translated": stats.strings_translated,
                    "tags_seen": dict(stats.tags_seen.most_common()),
                    "glossary_hits": dict(stats.glossary_hits),
                    "glossary_gaps": {
                        k: n for k, n in stats.glossary_gaps.most_common()
                    },
                    "glossary_autofilled": {
                        k: n for k, n in stats.glossary_autofilled.most_common()
                    },
                    "validation_failures": stats.validation_failures,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )


def print_report(
    stats: TranslationStats,
    out_path: Path,
    *,
    elapsed_s: float | None = None,
    model: str | None = None,
) -> None:
    print(f"\n=== Translation report ===")
    if model:
        print(f"  model:                {model}")
    if elapsed_s is not None:
        per_s = (stats.strings_translated / elapsed_s) if elapsed_s > 0 else 0
        print(f"  elapsed:              {elapsed_s:.1f}s  ({per_s:.1f} strings/s)")
    print(f"  entries processed:    {stats.entries_processed}")
    print(f"  strings translated:   {stats.strings_translated}")
    print(f"  output written:       {out_path}")
    print(f"\n  Tag frequency (top 15):")
    for tag, n in stats.tags_seen.most_common(15):
        print(f"    {tag:20} {n}")
    if stats.glossary_autofilled:
        print(
            f"\n  Glossary auto-fills ({len(stats.glossary_autofilled)} new terms, top 15):"
        )
        for entry, n in stats.glossary_autofilled.most_common(15):
            print(f"    {entry:60} {n}x")
        print(
            f"  (review with: .venv/bin/python scripts/audit_glossary.py --by-source)"
        )
    if stats.glossary_gaps:
        print(f"\n  Glossary gaps ({len(stats.glossary_gaps)} unique terms, top 15):")
        for gap, n in stats.glossary_gaps.most_common(15):
            print(f"    {gap:60} {n}x")
    if stats.validation_failures:
        print(f"\n  Validation failures: {len(stats.validation_failures)} (first 5):")
        for f in stats.validation_failures[:5]:
            print(f"    {f}")


if __name__ == "__main__":
    main()
