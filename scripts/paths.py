"""Shared path constants for i18n pipeline scripts.

Supports two repo layouts transparently:

  Current layout (scripts at repo root):
      REPO_ROOT/
          scripts/       ← this file lives here
          5etools-src/   ← git submodule
          i18n/
          js/render-i18n.js

  Legacy fork layout (backwards-compat):
      REPO_ROOT/
          data/          ← upstream files at root
          js/
          i18n/

In both cases UPSTREAM_ROOT points to the directory that contains
data/, js/, css/, *.html, etc.
"""

from pathlib import Path

SCRIPTS_DIR: Path = Path(__file__).resolve().parent
REPO_ROOT: Path = SCRIPTS_DIR.parent
I18N_ROOT: Path = REPO_ROOT / "i18n"

_submodule = REPO_ROOT / "5etools-src"
UPSTREAM_ROOT: Path = _submodule if _submodule.is_dir() else REPO_ROOT

# Legacy alias used by older scripts.  Prefer UPSTREAM_ROOT in new code.
FORK_ROOT = UPSTREAM_ROOT
