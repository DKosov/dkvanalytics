"""Project-root path setup for scripts run as files or imported as a package."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def add_root() -> Path:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    return ROOT


def setup_notebook() -> Path:
    """Chdir to the project root and put it on sys.path."""
    import os

    os.chdir(ROOT)
    return add_root()


def project_file(name: str) -> Path:
    path = Path(name)
    if path.is_file() or path.is_absolute():
        return path
    return ROOT / name
