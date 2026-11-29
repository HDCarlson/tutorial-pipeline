import pytest

from pipeline import storyboard
from pipeline.models import CaptionBeat, SceneSpec, Storyboard
from pipeline.storyboard import fit_length, parse_minutes

CAPTION = "This caption has exactly twelve words so it reads in four seconds."


def _sb(n_beats: int) -> Storyboard:
    scenes = [SceneSpec(title=f"s{i}", learning_goal="g", visual_plan="v", est_seconds=30,
                        captions=[CaptionBeat(text=CAPTION, visual_cue="c")] * 5)
              for i in range(n_beats // 5)]
    return Storyboard(title="t", summary="s", scenes=scenes)


@pytest.mark.parametrize("text,expected", [("5-7", (5, 7)), ("6", (5.5, 6.5)), ("", None),
                                           ("5 to 7 minutes", (5, 7))])
def test_parse_minutes(text, expected):
    assert parse_minutes(text) == expected


def test_fit_length_expands_short_script(monkeypatch):
    requests = []

    def fake_revise(project, current, instructions):
        requests.append(instructions)
        return _sb(75)  # ~6.1 min

    monkeypatch.setattr(storyboard, "revise_storyboard", fake_revise)
    result = fit_length(None, _sb(20), (5, 7), say=lambda m: None)  # ~1.6 min
    assert len(requests) == 1 and "longer" in requests[0]
    assert 5 <= result.estimated_seconds() / 60 <= 7


def test_fit_length_accepts_script_in_range(monkeypatch):
    monkeypatch.setattr(storyboard, "revise_storyboard", lambda *a: pytest.fail("no revise"))
    sb = _sb(75)
    assert fit_length(None, sb, (5, 7), say=lambda m: None) is sb


def test_fit_length_gives_up_after_max_attempts(monkeypatch):
    calls = []
    monkeypatch.setattr(storyboard, "revise_storyboard",
                        lambda p, c, i: calls.append(i) or _sb(200))  # always far too long
    fit_length(None, _sb(200), (5, 7), say=lambda m: None)
    assert len(calls) == storyboard.MAX_LENGTH_FIXES and "shorter" in calls[0]


class _Proj:
    def __init__(self, d):
        self.dir, self.name, self.notes = d, "demo", None


def test_review_saves_notes_and_draft(monkeypatch, tmp_path):
    from pipeline.models import ScriptReview
    improved = _sb(75)
    seen = {}

    def fake_ask(prompt, cls, **kw):
        seen.update(kw, cls=cls)
        return ScriptReview(issues=["Scene 2: defined s before using it"], storyboard=improved)

    monkeypatch.setattr(storyboard, "ask_model", fake_ask)
    out = storyboard.review_storyboard(_Proj(tmp_path), _sb(75), say=lambda m: None)
    assert out is improved and seen["stage"] == "review" and seen["cls"] is ScriptReview
    assert "defined s" in (tmp_path / "review.md").read_text("utf-8")
    assert (tmp_path / "script.draft.md").exists()


def test_review_failure_keeps_draft(monkeypatch, tmp_path):
    from pipeline.llm import ClaudeError

    def boom(*a, **k):
        raise ClaudeError("bad json")

    monkeypatch.setattr(storyboard, "ask_model", boom)
    draft = _sb(20)
    assert storyboard.review_storyboard(_Proj(tmp_path), draft, say=lambda m: None) is draft


def test_create_storyboard_reviews_by_default(monkeypatch):
    calls = []
    monkeypatch.setattr(storyboard, "_draft", lambda *a: _sb(20))
    monkeypatch.setattr(storyboard, "review_storyboard", lambda p, sb, *a: calls.append(1) or sb)
    monkeypatch.setattr(storyboard.config, "SCRIPT_REVIEW", True)
    storyboard.create_storyboard(None, say=lambda m: None)
    storyboard.create_storyboard(None, say=lambda m: None, review=False)
    assert calls == [1]
