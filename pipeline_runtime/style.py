"""Shared look and caption system for every generated scene.

Generated scenes do:

    from manim import *
    from pipeline_runtime.style import *

    class MainScene(EduScene):
        def construct(self):
            self.caption("Any repeating wave hides simpler waves inside it.")
            ...animations for this beat...
            self.caption("Next idea...")

`self.caption()` swaps the bottom caption and guarantees the *previous* caption stayed up
long enough to read. Caption timings are logged so the pipeline can build an .srt file.
"""

from __future__ import annotations

import json
import os
import shutil
import textwrap

from manim import (
    BLUE_C, DOWN, GREEN_C, GREY_B, ORANGE, RED_C, TEAL_C, UP, WHITE, YELLOW,
    FadeIn, FadeOut, Scene, Tex, Text, VGroup, config,
)

# ---- palette (3Blue1Brown-ish) -------------------------------------------------------------
BACKGROUND = "#0E1116"
PRIMARY = BLUE_C      # main objects
SECONDARY = TEAL_C
ACCENT = YELLOW       # highlights / the thing to look at
POSITIVE = GREEN_C
NEGATIVE = RED_C
WARM = ORANGE
MUTED = GREY_B
TEXT_COLOR = WHITE

# ---- layout ---------------------------------------------------------------------------------
# Frame is 14.22 x 8 units (x in [-7.1, 7.1], y in [-4, 4]).
# The bottom strip y < CONTENT_BOTTOM is reserved for captions.
CONTENT_BOTTOM = -2.5
CONTENT_TOP = 3.7
CAPTION_Y = -3.25
CAPTION_MAX_WIDTH = 12.5
CAPTION_FONT_SIZE = 30
from .timing import MIN_CAPTION_SECONDS, WORDS_PER_SECOND, reading_time  # noqa: F401  (re-exported)
# Explicit self.wait() calls in scenes are capped so a scene never just sits there.
MAX_WAIT = 1.0

LATEX_AVAILABLE = bool(shutil.which("latex") and shutil.which("dvisvgm"))


def make_caption(text: str):
    """Build a caption mobject: wrapped, centred in the caption strip, inline $math$ supported."""
    lines = textwrap.wrap(text, width=62) or [""]
    if "$" in text and LATEX_AVAILABLE:
        mob = Tex(r"\\".join(lines), font_size=CAPTION_FONT_SIZE + 4, color=TEXT_COLOR)
    else:
        plain = "\n".join(lines).replace("$", "")
        mob = Text(plain, font_size=CAPTION_FONT_SIZE, color=TEXT_COLOR, line_spacing=0.9)
    if mob.width > CAPTION_MAX_WIDTH:
        mob.scale_to_fit_width(CAPTION_MAX_WIDTH)
    if mob.height > 1.25:
        mob.scale_to_fit_height(1.25)
    mob.move_to([0, CAPTION_Y, 0])
    return mob


class EduScene(Scene):
    """Base class for all generated scenes."""

    def setup(self):
        self.camera.background_color = BACKGROUND
        self._cap = None
        self._cap_text = ""
        self._cap_start = 0.0
        self._cap_min = 0.0
        self._cap_log: list[dict] = []

    # -- captions ---------------------------------------------------------------------------
    def caption(self, text: str, run_time: float = 0.5):
        """Replace the current caption (waits first if the old one hasn't been readable long enough)."""
        self.hold_caption()
        self._close_log_entry()
        new = make_caption(text)
        anims = [FadeIn(new, shift=0.15 * UP)]
        if self._cap is not None:
            anims.append(FadeOut(self._cap, shift=0.15 * UP))
        start = self.time
        self.play(*anims, run_time=run_time)
        self._cap, self._cap_text = new, text
        self._cap_start, self._cap_min = start, reading_time(text)

    def reading_time_left(self) -> float:
        """Seconds until the current caption has been readable long enough (0 if it has).

        Use it to size a continuous animation so it fills the caption instead of a still pause:
            self.play(t.animate.set_value(5), run_time=max(1.5, self.reading_time_left()))
        """
        if self._cap is None:
            return 0.0
        return max(0.0, self._cap_start + self._cap_min - self.time)

    def hold_caption(self):
        """Wait until the current caption has been on screen for its minimum reading time."""
        remaining = self.reading_time_left()
        if remaining > 0.05:
            Scene.wait(self, remaining)  # not capped: captions must stay readable

    def wait(self, duration: float = 1.0, *args, **kwargs):
        """Like Scene.wait, but capped at MAX_WAIT seconds to keep videos moving."""
        return super().wait(min(duration, MAX_WAIT), *args, **kwargs)

    def clear_caption(self, run_time: float = 0.4):
        self.hold_caption()
        self._close_log_entry()
        if self._cap is not None:
            self.play(FadeOut(self._cap), run_time=run_time)
            self._cap, self._cap_text = None, ""

    def _close_log_entry(self):
        if self._cap is not None:
            self._cap_log.append(
                {"text": self._cap_text, "start": round(self._cap_start, 3), "end": round(self.time, 3)}
            )

    def tear_down(self):
        self.hold_caption()
        Scene.wait(self, 0.3)
        self._close_log_entry()
        self._cap = None
        log_path = os.environ.get("PIPELINE_CAPTION_LOG")
        if log_path:
            with open(log_path, "w", encoding="utf-8") as f:
                json.dump(self._cap_log, f, indent=1)

    # -- helpers ------------------------------------------------------------------------------
    def clear_content(self, run_time: float = 0.6):
        """Fade out everything except the caption."""
        others = [m for m in self.mobjects if m is not self._cap]
        if others:
            self.play(*[FadeOut(m) for m in others], run_time=run_time)


def fit_in_content(mob, margin: float = 0.3):
    """Scale down / shift `mob` so it lies fully inside the content area (above the captions)."""
    max_w = config.frame_width - 2 * margin
    max_h = (CONTENT_TOP - CONTENT_BOTTOM) - margin
    if mob.width > max_w:
        mob.scale_to_fit_width(max_w)
    if mob.height > max_h:
        mob.scale_to_fit_height(max_h)
    half_w = config.frame_width / 2 - margin
    dx = max(0, -half_w - mob.get_left()[0]) - max(0, mob.get_right()[0] - half_w)
    dy = max(0, CONTENT_BOTTOM - mob.get_bottom()[1]) - max(0, mob.get_top()[1] - CONTENT_TOP)
    mob.shift([dx, dy, 0])
    return mob


def title_card(title: str, subtitle: str | None = None) -> VGroup:
    t = Text(title, font_size=52, color=TEXT_COLOR, weight="BOLD")
    if t.width > 12:
        t.scale_to_fit_width(12)
    group = VGroup(t)
    if subtitle:
        s = Text(subtitle, font_size=28, color=MUTED)
        if s.width > 11:
            s.scale_to_fit_width(11)
        group.add(s.next_to(t, DOWN, buff=0.35))
    return group.move_to([0, 0.5, 0])


__all__ = [
    "EduScene", "make_caption", "title_card", "fit_in_content", "reading_time", "LATEX_AVAILABLE",
    "BACKGROUND", "PRIMARY", "SECONDARY", "ACCENT", "POSITIVE", "NEGATIVE", "WARM", "MUTED",
    "TEXT_COLOR", "CONTENT_BOTTOM", "CONTENT_TOP", "CAPTION_Y",
]
