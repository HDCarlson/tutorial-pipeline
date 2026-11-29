"""Bring the user's notes into the project folder (Claude reads them from there with its Read tool).

For PDFs an optional page selection ("1-3, 5, 8-") is applied here: only the chosen pages are
written to the project's notes.pdf, so Claude never sees the rest.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .config import Project

SUPPORTED = {".pdf", ".md", ".markdown", ".txt"}


def pdf_page_count(path: Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(str(path)).pages)


def parse_pages(spec: str, n_pages: int) -> list[int]:
    """Parse a 1-based page spec like "1-3, 5, 8-" into sorted unique 0-based indices.

    Empty / "all" selects every page. Raises ValueError with a readable message.
    """
    spec = (spec or "").strip().lower()
    if spec in ("", "all", "*"):
        return list(range(n_pages))
    chosen: set[int] = set()
    for part in re.split(r"[,\s;]+", spec):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*-\s*(\d*)|(\d+)", part)
        if not m:
            raise ValueError(f"Can't read page range {part!r}. Use e.g. 1-3, 5, 8-")
        if m.group(3):
            start = end = int(m.group(3))
        else:
            if not m.group(1) and not m.group(2):
                raise ValueError(f"Can't read page range {part!r}.")
            start = int(m.group(1)) if m.group(1) else 1
            end = int(m.group(2)) if m.group(2) else n_pages
        if start < 1 or end > n_pages or start > end:
            raise ValueError(f"Page range {part!r} is outside 1-{n_pages}.")
        chosen.update(range(start - 1, end))
    if not chosen:
        raise ValueError("No pages selected.")
    return sorted(chosen)


def describe_pages(indices: list[int]) -> str:
    """[0,1,2,4] -> '1-3, 5'"""
    out, i = [], 0
    while i < len(indices):
        j = i
        while j + 1 < len(indices) and indices[j + 1] == indices[j] + 1:
            j += 1
        a, b = indices[i] + 1, indices[j] + 1
        out.append(str(a) if a == b else f"{a}-{b}")
        i = j + 1
    return ", ".join(out)


def import_notes(src: Path, project: Project, pages: str | None = None) -> Path:
    src = src.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Notes file not found: {src}")
    ext = src.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Unsupported notes type {ext!r}; use one of {sorted(SUPPORTED)}")
    if pages and pages.strip().lower() not in ("all", "*") and ext != ".pdf":
        raise ValueError("Page selection only works for PDF notes.")

    project.dir.mkdir(parents=True, exist_ok=True)
    for old in project.dir.glob("notes.*"):
        old.unlink()
    dest = project.dir / f"notes{ext}"
    source_info = {"source": src.name}

    if ext == ".pdf":
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(src))
        indices = parse_pages(pages or "", len(reader.pages))
        if len(indices) == len(reader.pages):
            shutil.copy2(src, dest)
        else:
            writer = PdfWriter()
            for i in indices:
                writer.add_page(reader.pages[i])
            with dest.open("wb") as f:
                writer.write(f)
        source_info.update(total_pages=len(reader.pages), pages=describe_pages(indices))
    else:
        shutil.copy2(src, dest)

    (project.dir / "notes_source.json").write_text(json.dumps(source_info, indent=1), encoding="utf-8")
    return dest
