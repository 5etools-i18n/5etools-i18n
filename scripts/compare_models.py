"""Run the translator pipeline against the same input with several models
and write each result into a sibling folder for side-by-side review.

Defaults to:
  source: data/class/class-cleric.json
  limit:  3 entries per top-level array (so the run is short)
  models: gemma3:27b, mistral-small:24b, qwen3:32b, hf.co/tencent/Hy-MT2-7B-GGUF
  output: i18n/_compare/<safe-model-name>/cleric.json

Each per-model run also dumps a `report.json` next to the output, so the
caller can post-process metrics (elapsed, tag counts, glossary gaps, ...).

We pass `--no-glossary-save` so the comparison doesn't pollute the human
glossary with LLM auto-fills from whichever model happened to run first.

Usage:
  .venv/bin/python scripts/compare_models.py
  .venv/bin/python scripts/compare_models.py \\
      --source data/spells/spells-phb.json --limit 2 \\
      --models gemma3:27b mistral-small:24b
"""

from __future__ import annotations
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from paths import I18N_ROOT, SCRIPTS_DIR  # noqa: E402

DEFAULT_MODELS = [
    "gemma3:27b",
    "mistral-small:24b",
    "qwen3:32b",
    "hf.co/tencent/Hy-MT2-7B-GGUF",
]

DEFAULT_SOURCE = "data/class/class-cleric.json"
DEFAULT_LIMIT  = 3
DEFAULT_OUT_BASE = I18N_ROOT / "_compare"


def safe_name(model: str) -> str:
    """Convert a model tag to a filename-safe folder name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model).strip("_")


def run_one(model: str, source: str, limit: int, out_base: Path,
            lang: str, backend: str) -> dict:
    """Run translate.py for one model. Returns the parsed report dict."""
    folder = out_base / safe_name(model)
    folder.mkdir(parents=True, exist_ok=True)
    out_file    = folder / Path(source).name
    report_file = folder / "report.json"

    cmd = [
        str(I18N_ROOT / ".venv" / "bin" / "python"),
        str(SCRIPTS_DIR / "translate.py"),
        "--source",      source,
        "--out",         str(out_file),
        "--report-json", str(report_file),
        "--limit",       str(limit),
        "--lang",        lang,
        "--backend",     backend,
        "--model",       model,
        "--no-glossary-save",
        "--skip-preflight",     # preflight already validated upstream
    ]
    print(f"\n{'=' * 78}")
    print(f"  >>> {model}  ->  {folder.relative_to(I18N_ROOT)}")
    print(f"{'=' * 78}")
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=SCRIPTS_DIR.parent)
    elapsed = time.monotonic() - t0
    status  = "ok" if proc.returncode == 0 else f"FAILED (exit {proc.returncode})"
    print(f"  <<< {model}: {status} in {elapsed:.1f}s")

    if report_file.exists():
        try:
            return json.loads(report_file.read_text())
        except Exception as e:
            return {"model": model, "error": f"could not parse report: {e}"}
    return {"model": model, "error": "no report.json emitted"}


def print_summary(reports: list[dict]) -> None:
    print("\n" + "=" * 78)
    print("  COMPARISON SUMMARY")
    print("=" * 78)
    rows = []
    for r in reports:
        rows.append([
            r.get("model", "?"),
            r.get("elapsed_s", "?"),
            r.get("strings_translated", "?"),
            len(r.get("glossary_autofilled", {})),
            len(r.get("glossary_gaps", {})),
            len(r.get("validation_failures", [])),
        ])
    headers = ["model", "elapsed_s", "strings", "autofills", "gaps", "validation_fail"]
    widths  = [max(len(str(r[i])) for r in rows + [headers]) for i in range(len(headers))]
    fmt = "  " + "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    print("  " + "  ".join("-" * w for w in widths))
    for row in rows:
        print(fmt.format(*[str(x) for x in row]))
    print()
    print("Inspect translations in each i18n/_compare/<model>/ folder.")
    print("Diff two outputs with e.g.:")
    print("  diff i18n/_compare/gemma3_27b/class-cleric.json \\")
    print("       i18n/_compare/mistral-small_24b/class-cleric.json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source",  default=DEFAULT_SOURCE,
                    help="5etools file to translate (repo-relative)")
    ap.add_argument("--limit",   type=int, default=DEFAULT_LIMIT,
                    help="entries per top-level array to translate")
    ap.add_argument("--models",  nargs="+", default=DEFAULT_MODELS,
                    help="space-separated list of Ollama model tags")
    ap.add_argument("--out-base", default=str(DEFAULT_OUT_BASE),
                    help="folder under which per-model output dirs are written")
    ap.add_argument("--lang",    default="fr", help="target language code")
    ap.add_argument("--backend", default="ollama", help="backend used for all models")
    args = ap.parse_args()

    out_base = Path(args.out_base)
    out_base.mkdir(parents=True, exist_ok=True)
    print(f"[compare] source       = {args.source}")
    print(f"[compare] limit/array  = {args.limit}")
    print(f"[compare] lang/backend = {args.lang} / {args.backend}")
    print(f"[compare] models       = {args.models}")
    print(f"[compare] out base     = {out_base.relative_to(I18N_ROOT)}")

    reports = []
    for m in args.models:
        reports.append(run_one(m, args.source, args.limit, out_base,
                               args.lang, args.backend))

    # Write a top-level combined report for quick scripted inspection.
    (out_base / "summary.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2) + "\n"
    )
    print_summary(reports)


if __name__ == "__main__":
    main()
