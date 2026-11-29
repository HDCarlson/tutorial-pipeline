"""Paths, tool discovery and tunables."""

from __future__ import annotations

import glob
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "output"
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# Claude Code model alias used for every call ("opus", "sonnet", or a full model id).
MODEL = os.environ.get("PIPELINE_MODEL", "opus")
MAX_FIX_ATTEMPTS = 3
CODEGEN_WORKERS = 2  # parallel `claude -p` calls; kept low for subscription rate limits
RENDER_WORKERS = 2
CLAUDE_TIMEOUT_S = 900

QUALITY_FLAGS = {"l": "-ql", "m": "-qm", "h": "-qh", "k": "-qk"}


def _extend_path_for_miktex() -> None:
    """MiKTeX's per-user install may not be on PATH in already-open shells."""
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/MiKTeX/miktex/bin/x64",
        Path(os.environ.get("ProgramFiles", "")) / "MiKTeX/miktex/bin/x64",
    ]
    for c in candidates:
        if c.is_dir() and str(c) not in os.environ.get("PATH", ""):
            os.environ["PATH"] = str(c) + os.pathsep + os.environ.get("PATH", "")


_extend_path_for_miktex()


def find_claude() -> str | None:
    """CLAUDE_BIN env var > `claude` on PATH > newest VS Code extension's bundled binary."""
    if env := os.environ.get("CLAUDE_BIN"):
        return env
    if on_path := shutil.which("claude"):
        return on_path
    pattern = os.path.expandvars(
        r"%USERPROFILE%\.vscode\extensions\anthropic.claude-code-*\resources\native-binary\claude.exe"
    )
    hits = glob.glob(pattern)

    def version_key(p: str) -> tuple[int, ...]:
        ver = Path(p).parents[2].name.split("-")[2]  # anthropic.claude-code-2.1.326-win32-arm64
        return tuple(int(x) for x in ver.split(".") if x.isdigit())

    return max(hits, key=version_key) if hits else None


def has_latex() -> bool:
    return bool(shutil.which("latex") and shutil.which("dvisvgm"))


@dataclass(frozen=True)
class Project:
    name: str

    @property
    def dir(self) -> Path:
        return OUTPUT_DIR / self.name

    notes = property(lambda s: next(iter(sorted(s.dir.glob("notes.*"))), None))
    script_md = property(lambda s: s.dir / "script.md")
    storyboard_json = property(lambda s: s.dir / "storyboard.json")
    state_json = property(lambda s: s.dir / "state.json")
    scenes_dir = property(lambda s: s.dir / "scenes")
    renders_dir = property(lambda s: s.dir / "renders")
    media_dir = property(lambda s: s.dir / "media")
    final_mp4 = property(lambda s: s.dir / "final.mp4")
    final_srt = property(lambda s: s.dir / "final.srt")

    def scene_stem(self, index: int) -> str:
        return f"scene_{index + 1:02d}"
