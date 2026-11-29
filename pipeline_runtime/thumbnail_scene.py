"""Thumbnail template, rendered as a single still frame (manim -s) by pipeline/thumbnail.py.

Its content comes from the PIPELINE_THUMBNAIL environment variable, a JSON object with
"title", "equation" (raw LaTeX, may be empty) and "badge" (e.g. a section number, may be empty).
No Claude call is involved.
"""

import json
import os
import textwrap

from manim import (DOWN, LEFT, ORIGIN, RIGHT, UP, Line, MathTex, RoundedRectangle, Scene, Text,
                   VGroup, config)  # noqa: F401

from pipeline_runtime.style import ACCENT, BACKGROUND, LATEX_AVAILABLE, SECONDARY, TEXT_COLOR


def _title(text: str) -> VGroup:
    lines = textwrap.wrap(text, width=24)[:3] or ["Untitled"]
    group = VGroup(*[Text(line, font_size=84, weight="BOLD", color=TEXT_COLOR) for line in lines])
    group.arrange(DOWN, aligned_edge=LEFT, buff=0.22)
    max_w = config.frame_width - 1.6
    if group.width > max_w:
        group.scale_to_fit_width(max_w)
    return group


class ThumbnailScene(Scene):
    def construct(self):
        self.camera.background_color = BACKGROUND
        data = json.loads(os.environ.get("PIPELINE_THUMBNAIL", "{}"))
        left_x = -config.frame_width / 2 + 0.8

        title = _title(data.get("title", ""))
        bar = Line(UP, DOWN, color=ACCENT, stroke_width=10).set_height(title.height + 0.3)
        bar.next_to(title, LEFT, buff=0.3)
        block = VGroup(bar, title)

        parts = [block]
        eq_src = (data.get("equation") or "").strip()
        if eq_src and LATEX_AVAILABLE:
            try:
                eq = MathTex(eq_src, color=SECONDARY)
                eq.scale_to_fit_height(min(1.3, eq.height * 1.6))
                if eq.width > config.frame_width - 2:
                    eq.scale_to_fit_width(config.frame_width - 2)
                parts.append(eq)
            except Exception:  # bad LaTeX: the thumbnail still works without the equation
                pass

        content = VGroup(*parts).arrange(DOWN, aligned_edge=LEFT, buff=0.7)
        content.move_to(ORIGIN).set_x(left_x + content.width / 2)
        self.add(content)

        badge_text = (data.get("badge") or "").strip()
        if badge_text:
            label = Text(badge_text, font_size=40, weight="BOLD", color=BACKGROUND)
            pill = RoundedRectangle(corner_radius=0.25, width=label.width + 0.6,
                                    height=label.height + 0.4, fill_color=ACCENT,
                                    fill_opacity=1, stroke_width=0)
            badge = VGroup(pill, label.move_to(pill))
            badge.to_corner(DOWN + RIGHT, buff=0.5)  # bottom: long titles reach the top-right
            self.add(badge)
