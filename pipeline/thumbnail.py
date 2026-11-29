"""Make a 1280x720 thumbnail.png for a video from its script - locally, with no Claude call.

The title, one key equation and (if the project name starts with one) a section number are laid
out by pipeline_runtime/thumbnail_scene.py and rendered by Manim as a single frame.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

from . import config
from .config import Project
from .models import Storyboard

TEMPLATE = config.ROOT / "pipeline_runtime" / "thumbnail_scene.py"
TIMEOUT_S = 300


def pick_equation(sb: Storyboard) -> str:
    """The key display equation: the first reasonably sized one, preferring later scenes'
    'central result' over scene 1's teaser (scene 1 only if nothing else qualifies)."""
    def ok(m: str) -> bool:
        return 6 <= len(m) <= 70 and "\\begin" not in m and "\\\\" not in m

    ordered = [s for s in sb.scenes[1:]] + sb.scenes[:1]
    for scene in ordered:
        for m in scene.math:
            if ok(m.strip()):
                return m.strip()
    return ""


def badge_for(name: str) -> str:
    """'5.1-5.2-Laplace-Transform' -> '§5.1-5.2'; names without a section number -> ''."""
    m = re.match(r"(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)+)?)(?:-|$)", name)
    return f"§{m.group(1)}" if m and "." in m.group(1) else ""


def make_thumbnail(project: Project, sb: Storyboard) -> tuple[bool, str]:
    """Render project/thumbnail.png. Returns (ok, message)."""
    media = project.media_dir / "thumbnail"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(config.ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PIPELINE_THUMBNAIL"] = json.dumps({
        "title": sb.title, "equation": pick_equation(sb), "badge": badge_for(project.name),
    })
    cmd = [sys.executable, "-m", "manim", "render", "-s", "-r", "1280,720", "--format", "png",
           "--disable_caching", "--media_dir", str(media), str(TEMPLATE), "ThumbnailScene"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, cwd=project.dir, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return False, "thumbnail render timed out"
    pngs = sorted(media.rglob("ThumbnailScene*.png"), key=lambda p: p.stat().st_mtime)
    if proc.returncode != 0 or not pngs:
        return False, (proc.stdout + proc.stderr)[-800:]
    dest = project.dir / "thumbnail.png"
    shutil.copyfile(pngs[-1], dest)
    return True, str(dest)
