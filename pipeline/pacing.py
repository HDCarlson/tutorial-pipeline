"""Measure how dynamic a rendered scene is, and describe its still stretches for a rework prompt.

Frames are compared pixel by pixel (ffmpeg's freezedetect averages over the whole frame and calls
a small moving dot "frozen", so it isn't precise enough here). Each frame interval is classified:

- frozen: practically nothing changes (< ~0.002% of pixels)
- low motion: only something tiny changes (< 0.05% of pixels, e.g. a small dot creeping along)
- moving: anything more
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

FROZEN_FRACTION = 2e-5      # share of changed pixels below which a frame counts as frozen
LOW_MOTION_FRACTION = 5e-4  # below this: "only something tiny is moving"
PIXEL_THRESHOLD = 12        # grey-level change that counts as a changed pixel
MIN_STILL_RUN = 1.0         # report still stretches at least this long (seconds)
MIN_LOW_RUN = 3.0           # report low-motion stretches at least this long
IGNORE_TAIL_S = 0.5         # the scene's last moment may rest
SAMPLE_FPS = 15             # frames are compared at about this rate

# A scene needs rework when any of these is exceeded.
MAX_STILL_RUN_S = 2.0       # longest completely still stretch
MAX_STILL_SHARE = 0.12      # share of the scene inside still stretches >= MIN_STILL_RUN
MAX_LOW_MOTION_SHARE = 0.55  # share of frames that are frozen or low-motion


@dataclass
class Pacing:
    duration: float
    still_runs: list[tuple[float, float]] = field(default_factory=list)      # (start, end)
    low_motion_runs: list[tuple[float, float]] = field(default_factory=list)
    low_motion_share: float = 0.0   # frozen + low-motion frames / all frames

    @property
    def longest_still(self) -> float:
        return max((b - a for a, b in self.still_runs), default=0.0)

    @property
    def still_share(self) -> float:
        return sum(b - a for a, b in self.still_runs) / self.duration if self.duration else 0.0

    def needs_rework(self) -> bool:
        return (self.longest_still > MAX_STILL_RUN_S or self.still_share > MAX_STILL_SHARE
                or self.low_motion_share > MAX_LOW_MOTION_SHARE)

    def score(self) -> float:
        """Lower is better (used to decide whether a rework actually helped)."""
        return self.still_share * 2 + self.low_motion_share + max(0.0, self.longest_still - 1) / 10

    def summary(self) -> str:
        return (f"longest still {self.longest_still:.1f}s, still {self.still_share:.0%}, "
                f"low motion {self.low_motion_share:.0%}")

    def describe(self, captions: list[dict]) -> str:
        """Human-readable problem list with timestamps and the caption on screen at the time."""

        def caption_at(t: float) -> str:
            for i, c in enumerate(captions, 1):
                if c["start"] <= t < c["end"]:
                    return f'caption {i} ("{c["text"][:70]}", shown {c["start"]:.1f}-{c["end"]:.1f}s)'
            return "no caption"

        lines = [f"Scene length {self.duration:.1f}s. Measured: {self.summary()}."]
        for a, b in self.still_runs:
            lines.append(f"- COMPLETELY STILL {a:.1f}-{b:.1f}s ({b - a:.1f}s) during {caption_at((a + b) / 2)}")
        for a, b in self.low_motion_runs:
            lines.append(f"- only something tiny moves {a:.1f}-{b:.1f}s ({b - a:.1f}s) during "
                         f"{caption_at((a + b) / 2)}")
        return "\n".join(lines)


def _runs(flags: list[bool], fps: float, min_len: float, limit: float) -> list[tuple[float, float]]:
    runs, start = [], None
    for i, f in enumerate(flags + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            a, b = start / fps, min(i / fps, limit)
            if b - a >= min_len:
                runs.append((round(a, 2), round(b, 2)))
            start = None
    return runs


def analyze(video: Path) -> Pacing:
    import av
    import numpy as np

    with av.open(str(video)) as container:
        stream = container.streams.video[0]
        video_fps = float(stream.average_rate or 30)
        step = max(1, round(video_fps / SAMPLE_FPS))  # same sensitivity at 15, 30 or 60 fps
        fps = video_fps / step
        width = min(stream.codec_context.width or 854, 854)
        prev = None
        changed: list[float] = []
        for i, frame in enumerate(container.decode(stream)):
            if i % step:
                continue
            g = frame.reformat(width=width, height=int(width * 9 / 16), format="gray").to_ndarray()
            g = g.astype(np.int16)
            if prev is not None:
                changed.append(float((np.abs(g - prev) > PIXEL_THRESHOLD).mean()))
            prev = g
    duration = (len(changed) + 1) / fps
    limit = max(0.0, duration - IGNORE_TAIL_S)
    n_used = max(1, int(limit * fps))
    frozen = [c < FROZEN_FRACTION for c in changed]
    low = [c < LOW_MOTION_FRACTION for c in changed]
    still_runs = _runs(frozen, fps, MIN_STILL_RUN, limit)

    def mostly_still(a: float, b: float) -> bool:
        covered = sum(max(0.0, min(b, d) - max(a, c)) for c, d in still_runs)
        return covered > 0.8 * (b - a)

    return Pacing(
        duration=round(duration, 2),
        still_runs=still_runs,
        low_motion_runs=[r for r in _runs(low, fps, MIN_LOW_RUN, limit) if not mostly_still(*r)],
        low_motion_share=sum(low[:n_used]) / n_used,
    )


def load_captions(path: Path) -> list[dict]:
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []
