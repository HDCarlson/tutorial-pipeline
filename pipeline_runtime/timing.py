"""Caption timing (no manim import, so the pipeline can estimate video length cheaply)."""

import re

# Reading speed for captions: ~3 words/s is the usual subtitle standard (about 180 words/min).
WORDS_PER_SECOND = 3.0
MIN_CAPTION_SECONDS = 1.5
CAPTION_FADE_SECONDS = 0.5   # caption swap animation
TITLE_CARD_SECONDS = 4.0     # scene 1 opens with the title card


def reading_time(text: str) -> float:
    """Minimum seconds a caption stays on screen (inline $math$ counts as one word)."""
    words = len(re.sub(r"\$[^$]*\$", " x ", text).split())
    return max(MIN_CAPTION_SECONDS, words / WORDS_PER_SECOND + 0.4)


def estimate_scene_seconds(captions: list[str], first_scene: bool = False) -> float:
    """Expected scene length: animations play during the captions, so reading time dominates."""
    secs = sum(reading_time(c) + CAPTION_FADE_SECONDS for c in captions) + 0.3
    return secs + (TITLE_CARD_SECONDS if first_scene else 0.0)
