"""Translator backends.

Each backend takes (system_prompt, user_prompt) -> str. The user prompt
is a single JSON entry to translate; the backend returns the translated
JSON as a string for the caller to parse and validate.
"""

from __future__ import annotations
from abc import ABC, abstractmethod
import json
import os
import re


class Backend(ABC):
    # Short identifier recorded in the glossary as `model` for LLM-translated
    # entries (see SPEC.md §7).
    name: str = "abstract"
    # If False, the translator will NOT call this backend to auto-fill missing
    # glossary entries — it will only log the gap. (Stub returns input
    # unchanged, which isn't a real translation.)
    can_autofill: bool = True

    @abstractmethod
    def translate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> str: ...


# ---------- stub: offline placeholder for pipeline testing ----------------


class StubBackend(Backend):
    """Returns the input text unchanged (extracted from the user prompt's
    `ENGLISH:\\n...` block). Useful for piping-test the pipeline
    end-to-end without API calls."""

    name = "stub"
    can_autofill = False
    _MARKER = "ENGLISH:\n"

    def translate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> str:
        ix = user_prompt.rfind(self._MARKER)
        return user_prompt[ix + len(self._MARKER) :] if ix >= 0 else user_prompt


# ---------- ollama: local model via OpenAI-compatible endpoint ------------


class OllamaBackend(Backend):
    # Default num_ctx for Ollama. Ollama's runtime default is 4096, which
    # truncates our prompts as soon as the glossary slice grows. 8192 fits
    # typical D&D entries comfortably while staying fast on M-series silicon.
    DEFAULT_NUM_CTX = 8192
    # Output-token cap. We translate one string per call (string-by-string
    # mode). The longest D&D prose paragraph in the dataset is ~200 words
    # → ~300 French tokens + ~200 tokens of JSON scaffolding = ~500 tokens.
    # 800 gives ~60% headroom and bounds worst-case wall time to:
    #   800 tokens ÷ ~12 tok/s (mistral-small:24b) ≈ 65s
    #   800 tokens ÷ ~7  tok/s (qwen3:32b)         ≈ 115s
    # Raise this if you translate very long adventure-text paragraphs and
    # see truncated output; lower it to speed up runs on short class data.
    DEFAULT_NUM_PREDICT = 800
    # HTTP socket timeout — only triggers when Ollama itself hangs (crash,
    # deadlock, network loss), NOT during normal slow generation. Set well
    # above the worst-case generation time: 800 tokens ÷ 5 tok/s = 160s,
    # so 600s leaves a wide safety margin without masking real stalls.
    DEFAULT_CALL_TIMEOUT = 600

    def __init__(
        self,
        model: str,
        base_url: str,
        num_ctx: int | None = None,
        call_timeout: int | None = None,
        num_predict: int | None = None,
        keep_alive: str | None = None,
    ) -> None:
        import requests

        self._requests = requests
        self.model = model
        self.name = f"ollama:{model}"
        self.num_ctx = num_ctx or self.DEFAULT_NUM_CTX
        self.call_timeout = call_timeout or self.DEFAULT_CALL_TIMEOUT
        self.num_predict = num_predict or self.DEFAULT_NUM_PREDICT
        # Keep the model resident long enough that long pauses (e.g.
        # while our orchestration does CPU-bound walks) don't trigger an
        # unload. "30m" is plenty for a translation run; tune via config.
        self.keep_alive = keep_alive or "30m"
        # We use Ollama's native /api/chat endpoint. The OpenAI-compatible
        # /v1/chat/completions endpoint silently ignores options.num_ctx
        # (verified 2026-05-27 against ollama 0.12.6), which forces every
        # request to a 4k context — too small for our prompts and a silent
        # quality killer. Accept legacy ".../v1" base_url for compatibility.
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        self.url = base + "/api/chat"

    def translate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> str:
        body: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
        }
        # `think: false` suppresses chain-of-thought on qwen3 thinking models.
        # Only send it for qwen3 — other model families reject it with a 400.
        if "qwen3" in self.model.lower():
            body["think"] = False
        if json_mode:
            body["format"] = "json"
        r = self._requests.post(
            self.url,
            json={
                **body,
                "options": {
                    "num_ctx": self.num_ctx,
                    "num_predict": self.num_predict,
                    "temperature": 0,
                    # Anti-repetition: high penalty + window so the model
                    # doesn't lock into a French token loop on long inputs.
                    "repeat_penalty": 1.15,
                    "repeat_last_n": 256,
                },
            },
            timeout=self.call_timeout,
        )
        r.raise_for_status()
        return r.json()["message"]["content"]


# ---------- anthropic: cloud, for the initial bulk run --------------------


class AnthropicBackend(Backend):
    def __init__(self, model: str, api_key_env: str = "ANTHROPIC_API_KEY") -> None:
        from anthropic import Anthropic  # imported lazily

        api_key = os.environ.get(api_key_env)
        if not api_key:
            raise RuntimeError(f"Missing env var {api_key_env}")
        self.client = Anthropic(api_key=api_key)
        self.model = model
        self.name = model

    def translate(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True) -> str:
        msg = self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        return msg.content[0].text


# ---------- factory -------------------------------------------------------


def resolve_translator(config: dict, lang: str | None = None) -> dict:
    """Merge the top-level `translator:` block with any per-language override.

    The returned dict is the effective translator config the caller should
    pass to `build()`. Per-language values win over defaults; missing fields
    fall back to the top-level block.
    """
    base = dict(config.get("translator") or {})
    if lang:
        per_lang = ((config.get("languages") or {}).get(lang)) or {}
        base.update({k: v for k, v in per_lang.items() if v is not None})
    return base


def build(translator: dict) -> Backend:
    """Instantiate a backend from a resolved translator section.

    Use `resolve_translator(config, lang)` to compute the input first.
    """
    backend = translator.get("backend", "stub")
    if backend == "stub":
        return StubBackend()
    if backend == "ollama":
        return OllamaBackend(
            model=translator.get("model", "gemma3:27b"),
            base_url=translator.get("base_url", "http://localhost:11434/v1"),
            num_ctx=translator.get("num_ctx"),
            call_timeout=translator.get("call_timeout"),
            num_predict=translator.get("num_predict"),
            keep_alive=translator.get("keep_alive"),
        )
    if backend == "anthropic":
        return AnthropicBackend(
            model=translator.get("anthropic_model", "claude-sonnet-4-20250514"),
            api_key_env=translator.get("api_key_env", "ANTHROPIC_API_KEY"),
        )
    raise ValueError(f"Unknown backend: {backend!r}")
