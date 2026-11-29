"""Data model for a video: Storyboard -> scenes -> caption beats."""

from __future__ import annotations

import hashlib
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


def one_line(v: str) -> str:
    """Collapse all whitespace so every field survives the script.md round-trip."""
    return re.sub(r"\s+", " ", v or "").strip()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaptionBeat(_Strict):
    text: str = Field(
        description="On-screen caption shown for this beat (one or two short sentences). "
        "Inline math allowed as $...$ LaTeX."
    )
    visual_cue: str = Field(
        description="What the animation shows/does while this caption is on screen."
    )

    @field_validator("text", "visual_cue")
    @classmethod
    def _norm(cls, v: str) -> str:
        return one_line(v)


class SceneSpec(_Strict):
    title: str = Field(description="Short scene title.")
    learning_goal: str = Field(description="The single idea the viewer should take away.")
    visual_plan: str = Field(description="Overall visual approach for the scene.")
    math: list[str] = Field(
        default_factory=list,
        description="Key display equations as raw LaTeX (no surrounding $), in order of appearance.",
    )
    est_seconds: int = Field(ge=5, le=300, description="Target length in seconds.")
    captions: list[CaptionBeat] = Field(min_length=1)

    @field_validator("title", "learning_goal", "visual_plan")
    @classmethod
    def _norm(cls, v: str) -> str:
        return one_line(v)

    @field_validator("math")
    @classmethod
    def _norm_math(cls, v: list[str]) -> list[str]:
        return [one_line(m) for m in v if one_line(m)]

    def estimated_seconds(self, first_scene: bool = False) -> float:
        """Expected rendered length, from caption reading times (more reliable than est_seconds)."""
        from pipeline_runtime.timing import estimate_scene_seconds

        return estimate_scene_seconds([c.text for c in self.captions], first_scene)

    def spec_hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]


class Storyboard(_Strict):
    title: str
    summary: str = Field(description="One or two sentences describing the whole video.")
    scenes: list[SceneSpec] = Field(min_length=1)

    @field_validator("title", "summary")
    @classmethod
    def _norm(cls, v: str) -> str:
        return one_line(v)

    def estimated_seconds(self) -> float:
        return sum(s.estimated_seconds(i == 0) for i, s in enumerate(self.scenes))

    def beat_count(self) -> int:
        return sum(len(s.captions) for s in self.scenes)


class ScriptReview(_Strict):
    """The second-opinion editor's answer: what it found, and the improved storyboard."""
    issues: list[str] = Field(description="Each problem found and the change made, one short line "
                                          "each. Empty if the script needed no changes.")
    storyboard: Storyboard
