"""Paths, tool discovery and tunables."""

from __future__ import annotations

import glob
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def _default_output_dir() -> Path:
    """PIPELINE_OUTPUT_DIR > <repo>/output when run from a source checkout > ./output.

    (After `pip install .` the code lives in site-packages, which is no place for videos.)
    """
    if env := os.environ.get("PIPELINE_OUTPUT_DIR"):
        return Path(env).expanduser().resolve()
    if (ROOT / "pyproject.toml").exists():
        return ROOT / "output"
    return Path.cwd() / "output"


OUTPUT_DIR = _default_output_dir()

# Claude Code model alias used for every call ("sonnet", "opus", or a full model id).
# Sonnet is the default: every plan with Claude Code includes it, and it uses limits more slowly.
MODEL = os.environ.get("PIPELINE_MODEL", "sonnet")
FALLBACK_MODEL = "sonnet"  # used automatically if your plan can't use MODEL
MAX_FIX_ATTEMPTS = 3
# After rendering, measure each scene's pacing and ask Claude once to rework scenes that are too
# static (costs one extra Claude call per flagged scene). Set PIPELINE_PACING_REWORK=0 to only report.
PACING_REWORK = os.environ.get("PIPELINE_PACING_REWORK", "1") != "0"
# After drafting, a second, independent Claude call reviews the script for ease of understanding
# and flow and fixes what it finds (one extra call per video). Set PIPELINE_SCRIPT_REVIEW=0 to skip.
SCRIPT_REVIEW = os.environ.get("PIPELINE_SCRIPT_REVIEW", "1") != "0"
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


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


FFMPEG_HELP = ("ffmpeg (with ffprobe) is not on PATH; it is needed to join scenes into the final "
               "video. Install it (Windows: winget install Gyan.FFmpeg, macOS: brew install ffmpeg, "
               "Linux: your package manager), then open a new terminal.")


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
