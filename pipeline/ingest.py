"""Bring the user's notes into the project folder (Claude reads them from there with its Read tool)."""

from __future__ import annotations

import shutil
from pathlib import Path

from .config import Project

SUPPORTED = {".pdf", ".md", ".markdown", ".txt"}


def import_notes(src: Path, project: Project) -> Path:
    src = src.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Notes file not found: {src}")
    ext = src.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Unsupported notes type {ext!r}; use one of {sorted(SUPPORTED)}")
    project.dir.mkdir(parents=True, exist_ok=True)
    for old in project.dir.glob("notes.*"):
        old.unlink()
    dest = project.dir / f"notes{ext}"
    shutil.copy2(src, dest)
    return dest
