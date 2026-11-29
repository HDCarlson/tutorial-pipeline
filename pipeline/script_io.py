"""Storyboard <-> human-editable script.md (the review checkpoint)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

from .models import CaptionBeat, SceneSpec, Storyboard, one_line

HEADER = """<!--
  REVIEW AND EDIT THIS SCRIPT. Nothing is rendered until you run:
      python -m pipeline approve {name}
  Or ask Claude to change it:
      python -m pipeline revise {name} "make scene 2 simpler"

  Format (lines inside these comment markers are ignored):
    # Video title
    > summary: one or two sentences
    ## Scene N: Scene title          (numbers are ignored - file order is scene order)
    > goal: what the viewer should learn
    > seconds: 30                    (target length)
    visual: overall visual plan for the scene
    math: \\frac{a}{b} = c            (optional display equation, raw LaTeX, one per line)
    - [caption] text shown on screen  (inline math as $x^2$ is fine)
      [visual] what the animation does while this caption is shown
  Long text may continue on the next (indented) line. Add, delete or reorder scenes/captions freely.
-->
"""


class ScriptError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("script.md has problems:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------------------------- render --
def render_script(sb: Storyboard, project_name: str = "<name>") -> str:
    out = [HEADER.replace("{name}", project_name),f"# {sb.title}", f"> summary: {sb.summary}", ""]
    for i, sc in enumerate(sb.scenes, 1):
        out += [
            f"## Scene {i}: {sc.title}",
            f"> goal: {sc.learning_goal}",
            f"> seconds: {sc.est_seconds}",
            f"visual: {sc.visual_plan}",
        ]
        out += [f"math: {m}" for m in sc.math]
        out.append("")
        for beat in sc.captions:
            out += [f"- [caption] {beat.text}", f"  [visual] {beat.visual_cue}"]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ----------------------------------------------------------------------------------- parse --
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_SCENE_PREFIX = re.compile(r"^scene\s*\d*\s*[:.\-–—]\s*", re.I)


def _strip_comments(text: str) -> str:
    # keep line numbers stable by replacing comments with the same number of newlines
    return _COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def parse_script(text: str) -> Storyboard:
    errors: list[str] = []
    title: str | None = None
    summary = ""
    scenes: list[dict] = []
    scene_lines: list[int] = []
    append_to: Callable[[str], None] | None = None  # continuation target

    def cur_scene(n: int) -> dict | None:
        if not scenes:
            errors.append(f"line {n}: this line must be inside a scene (add a '## Scene' heading above it)")
            return None
        return scenes[-1]

    for n, raw in enumerate(_strip_comments(text).splitlines(), 1):
        line = raw.strip()
        if not line:
            append_to = None
            continue
        low = line.lower()

        if line.startswith("# "):
            if title is not None:
                errors.append(f"line {n}: second '# title' line - only one video title allowed")
            title = line[2:].strip()
            append_to = None
        elif low.startswith("> summary:"):
            summary = line.split(":", 1)[1].strip()
            def append_to(s):  # noqa: E306
                nonlocal summary
                summary += " " + s
        elif line.startswith("## "):
            heading = _SCENE_PREFIX.sub("", line[3:].strip()) or line[3:].strip()
            scenes.append({"title": heading, "learning_goal": "", "visual_plan": "",
                           "math": [], "est_seconds": None, "captions": []})
            scene_lines.append(n)
            append_to = None
        elif low.startswith("> goal:"):
            if (sc := cur_scene(n)) is not None:
                sc["learning_goal"] = line.split(":", 1)[1].strip()
                append_to = lambda s, sc=sc: sc.__setitem__("learning_goal", sc["learning_goal"] + " " + s)
        elif low.startswith("> seconds:"):
            if (sc := cur_scene(n)) is not None:
                val = re.sub(r"[^\d]", "", line.split(":", 1)[1])
                if not val:
                    errors.append(f"line {n}: '> seconds:' needs a whole number")
                else:
                    sc["est_seconds"] = int(val)
            append_to = None
        elif low.startswith("visual:"):
            if (sc := cur_scene(n)) is not None:
                sc["visual_plan"] = line.split(":", 1)[1].strip()
                append_to = lambda s, sc=sc: sc.__setitem__("visual_plan", sc["visual_plan"] + " " + s)
        elif low.startswith("math:"):
            if (sc := cur_scene(n)) is not None:
                sc["math"].append(line.split(":", 1)[1].strip().strip("$").strip())
                append_to = lambda s, sc=sc: sc["math"].__setitem__(-1, sc["math"][-1] + " " + s)
        elif re.match(r"^[-*]\s*\[caption\]", low):
            if (sc := cur_scene(n)) is not None:
                beat = {"text": re.sub(r"^[-*]\s*\[caption\]\s*", "", line, flags=re.I), "visual_cue": ""}
                sc["captions"].append(beat)
                append_to = lambda s, b=beat: b.__setitem__("text", b["text"] + " " + s)
        elif low.startswith("[visual]"):
            if (sc := cur_scene(n)) is not None:
                if not sc["captions"]:
                    errors.append(f"line {n}: '[visual]' must follow a '- [caption]' line")
                else:
                    beat = sc["captions"][-1]
                    beat["visual_cue"] = line[len("[visual]"):].strip()
                    append_to = lambda s, b=beat: b.__setitem__("visual_cue", b["visual_cue"] + " " + s)
        elif append_to is not None:
            append_to(line)
        else:
            errors.append(f"line {n}: don't understand this line: {line[:60]!r}")

    if title is None:
        errors.append("missing the '# Video title' line")
    if not scenes:
        errors.append("no scenes found (each scene starts with '## Scene N: Title')")
    for sc, n in zip(scenes, scene_lines):
        if not sc["captions"]:
            errors.append(f"line {n}: scene '{sc['title']}' has no '- [caption]' lines")
        if sc["est_seconds"] is None:  # estimate from caption length
            words = sum(len(c["text"].split()) for c in sc["captions"])
            sc["est_seconds"] = max(5, min(300, round(words / 2.6 * 1.4) + 4))
    if errors:
        raise ScriptError(errors)

    try:
        return Storyboard(
            title=title, summary=one_line(summary),
            scenes=[SceneSpec(**{**sc, "captions": [CaptionBeat(**b) for b in sc["captions"]]})
                    for sc in scenes],
        )
    except ValidationError as e:
        raise ScriptError([f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()])


# -------------------------------------------------------------------------------- files ---
def write_script(path: Path, sb: Storyboard, project_name: str) -> None:
    path.write_text(render_script(sb, project_name), encoding="utf-8")


def read_script(path: Path) -> Storyboard:
    return parse_script(path.read_text(encoding="utf-8"))


def snapshot_version(path: Path) -> Path:
    """Copy script.md to the next free script.vN.md and return that path."""
    n = 1
    while (dest := path.with_name(f"script.v{n}.md")).exists():
        n += 1
    shutil.copy2(path, dest)
    return dest
