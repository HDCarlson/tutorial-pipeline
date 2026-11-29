"""Stage 2: SceneSpec -> Manim CE source file (scenes/scene_NN.py)."""

from __future__ import annotations

import ast

from . import config
from .config import Project
from .llm import ClaudeError, ask_code, load_prompt
from .models import SceneSpec, Storyboard


def system_prompt() -> str:
    sp = load_prompt("manim_system.md")
    if not config.has_latex():
        sp += (
            "\n\n## IMPORTANT: LaTeX is NOT installed on this machine\n"
            "Do not use MathTex, Tex, Matrix, or anything else that needs LaTeX "
            "(e.g. NumberLine/Axes `include_numbers`, `get_axis_labels`, `Brace.get_tex`). "
            "Write math with `Text`, e.g. Text(\"f(x) = x²\"). Captions handle $...$ themselves.\n"
        )
    return sp


def _outline(sb: Storyboard, index: int) -> str:
    lines = [f"Video title: {sb.title}", f"Summary: {sb.summary}", "Scenes:"]
    for i, sc in enumerate(sb.scenes):
        mark = "  <-- THIS SCENE" if i == index else ""
        lines.append(f"  {i + 1}. {sc.title} - {sc.learning_goal}{mark}")
    return "\n".join(lines)


def codegen_prompt(sb: Storyboard, index: int) -> str:
    spec: SceneSpec = sb.scenes[index]
    position = (
        "This is the FIRST scene: open with the title card."
        if index == 0
        else "This is the LAST scene: end on a clean recap visual." if index == len(sb.scenes) - 1
        else "This is a middle scene: start from an empty screen."
    )
    return (
        f"{_outline(sb, index)}\n\n{position}\n\n"
        f"Write the Manim scene for scene {index + 1}. Its spec (JSON):\n"
        f"```json\n{spec.model_dump_json(indent=1)}\n```\n"
        f"Target length: at most about {spec.est_seconds} seconds - keep it moving, never pad. "
        f"There are {len(spec.captions)} caption beats; call self.caption() exactly that many times, in order."
    )


def check_code(code: str) -> None:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise ClaudeError(f"generated code has a syntax error: {e}") from e
    if not any(isinstance(n, ast.ClassDef) and n.name == "MainScene" for n in tree.body):
        raise ClaudeError("generated code does not define class MainScene")


def generate_scene(project: Project, sb: Storyboard, index: int) -> str:
    code = ask_code(codegen_prompt(sb, index), system=system_prompt(), cwd=project.dir)
    try:
        check_code(code)
    except ClaudeError as e:  # one retry with the problem stated
        code = ask_code(
            codegen_prompt(sb, index) + f"\n\nYour previous attempt was rejected: {e}",
            system=system_prompt(), cwd=project.dir,
        )
        check_code(code)
    return code


def pace_scene(project: Project, sb: Storyboard, index: int, code: str, problems: str) -> str:
    """Rework a scene that renders fine but was measured as too static."""
    prompt = (
        f"{codegen_prompt(sb, index)}\n\n"
        "The file below renders fine, but its rendered video was measured and is too static - "
        "the picture sits still or barely moves for too long:\n\n"
        f"{problems}\n\n"
        "Rework the animation following the Pacing rules: fill each listed stretch with meaningful "
        "motion tied to the caption shown at that time (build, transform, highlight, sweep a "
        "tracker, update a readout), drop or shorten waits, and size continuous animations with "
        "self.reading_time_left(). Keep every self.caption() text verbatim and in order, keep the "
        "content and everything that already works. Return the complete file.\n\n"
        f"```python\n{code}\n```"
    )
    reworked = ask_code(prompt, system=system_prompt(), cwd=project.dir, stage="pacing")
    check_code(reworked)
    return reworked


def fix_scene(project: Project, sb: Storyboard, index: int, code: str, error: str) -> str:
    prompt = (
        f"{codegen_prompt(sb, index)}\n\n"
        "The current file below FAILED to render. Fix the error while keeping the scene's intent, "
        "captions and pacing. If an API is the problem, use a simpler, well-known Manim CE "
        "alternative. Return the complete corrected file.\n\n"
        f"```python\n{code}\n```\n\nError output (tail):\n```\n{error}\n```"
    )
    fixed = ask_code(prompt, system=system_prompt(), cwd=project.dir, stage="fix")
    check_code(fixed)
    return fixed
