"""Stage 4: concatenate scene videos into final.mp4 and build final.srt from caption timings."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import Project


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


def _ts(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def assemble(project: Project, n_scenes: int) -> tuple[Path, list[str]]:
    """Returns (final video path, list of missing scene stems)."""
    videos, missing = [], []
    for i in range(n_scenes):
        stem = project.scene_stem(i)
        mp4 = project.renders_dir / f"{stem}.mp4"
        (videos if mp4.exists() else missing).append(mp4 if mp4.exists() else stem)
    if not videos:
        raise RuntimeError("No rendered scenes to assemble.")

    concat = project.dir / "concat.txt"
    concat.write_text(
        "".join(f"file '{v.resolve().as_posix()}'\n" for v in videos), encoding="utf-8"
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
         "-c", "copy", "-movflags", "+faststart", str(project.final_mp4)],
        check=True,
    )

    entries, offset = [], 0.0
    for v in videos:
        cap = v.with_name(f"{v.stem}.captions.json")
        if cap.exists():
            for c in json.loads(cap.read_text("utf-8")):
                text = c["text"].replace("$", "")
                entries.append((offset + c["start"], offset + c["end"], text))
        offset += _duration(v)
    project.final_srt.write_text(
        "\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(entries, 1)),
        encoding="utf-8",
    )
    return project.final_mp4, missing
