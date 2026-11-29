"""Per-project build state: lets re-approve rebuild only the scenes that changed."""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from .config import Project

_lock = threading.Lock()


def file_hash(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else None


class State:
    """state.json = {"scenes": {"scene_01": {"spec_hash", "code_hash", "render": {...}}}}"""

    def __init__(self, project: Project):
        self.path = project.state_json
        self.data = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {"scenes": {}}

    def scene(self, stem: str) -> dict:
        return self.data["scenes"].setdefault(stem, {})

    def update(self, stem: str, **fields) -> None:
        with _lock:
            self.scene(stem).update(fields)
            self.save()

    def drop_except(self, stems: set[str]) -> list[str]:
        gone = [s for s in self.data["scenes"] if s not in stems]
        for s in gone:
            del self.data["scenes"][s]
        self.save()
        return gone

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
