"""Hand-written smoke test for the toolchain (manim + LaTeX + ffmpeg + caption runtime).

Run from the project root:
    .venv\\Scripts\\python -m manim -ql examples/hello_scene.py MainScene
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from manim import *  # noqa: E402,F403
from pipeline_runtime.style import *  # noqa: E402,F403


class MainScene(EduScene):
    def construct(self):
        self.caption("Every repeating wave hides simpler waves inside it.")
        axes = Axes(x_range=[-PI, PI, PI / 2], y_range=[-1.5, 1.5, 1], x_length=10, y_length=4)
        axes.move_to([0, 0.0, 0])
        sine = axes.plot(lambda x: np.sin(x), color=PRIMARY)
        self.play(Create(axes), run_time=1)
        self.play(Create(sine), run_time=1.5)

        self.caption(r"Add a smaller, faster one: $\tfrac{1}{3}\sin(3x)$.")
        combo = axes.plot(lambda x: np.sin(x) + np.sin(3 * x) / 3, color=ACCENT)
        self.play(Transform(sine, combo), run_time=1.5)

        formula = MathTex(r"f(x) = \sum_{n\ \mathrm{odd}} \frac{1}{n}\sin(nx)", color=TEXT_COLOR)
        formula.next_to(axes, UP, buff=0.2)
        fit_in_content(formula)
        self.caption("Keep going, and the sum approaches a square wave.")
        self.play(Write(formula), run_time=1.5)
