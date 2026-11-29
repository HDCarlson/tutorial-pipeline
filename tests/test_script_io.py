import pytest

from pipeline.models import CaptionBeat, SceneSpec, Storyboard
from pipeline.script_io import ScriptError, parse_script, render_script


def _sample() -> Storyboard:
    return Storyboard(
        title="Fourier Series: Building Waves from Circles",
        summary="Any periodic wave is a sum of sines.",
        scenes=[
            SceneSpec(
                title="Why decompose a signal?",
                learning_goal="Periodic waves hide simpler waves.",
                visual_plan="Square wave draws itself, then fades to one sine.",
                math=[r"f(x) = \sum_{n} a_n \sin(nx)"],
                est_seconds=30,
                captions=[
                    CaptionBeat(text="Any repeating wave hides simpler waves.", visual_cue="square wave traced"),
                    CaptionBeat(text=r"Like $\sin(x)$ plus $\tfrac13\sin(3x)$.", visual_cue="two sines add"),
                ],
            ),
            SceneSpec(
                title="Scene 2: Not a prefix",
                learning_goal="g",
                visual_plan="v",
                est_seconds=12,
                captions=[CaptionBeat(text="Only one beat: with a colon", visual_cue="")],
            ),
        ],
    )


def test_round_trip_is_identical():
    sb = _sample()
    assert parse_script(render_script(sb, "demo")) == sb


def test_hand_edits_continuations_and_defaults():
    text = """
# My Video
> summary: first part
  continues here

## Scene 7 - Intro
> goal: learn
visual: plan that is
   long
- [caption] Hello
  world.
  [visual] a dot appears
* [caption] Second
"""
    sb = parse_script(text)
    assert sb.summary == "first part continues here"
    sc = sb.scenes[0]
    assert sc.title == "Intro"
    assert sc.visual_plan == "plan that is long"
    assert [c.text for c in sc.captions] == ["Hello world.", "Second"]
    assert sc.captions[0].visual_cue == "a dot appears"
    assert 5 <= sc.est_seconds <= 300  # estimated when '> seconds:' is missing


def test_errors_have_line_numbers():
    text = "# T\n\n## Scene 1: A\n> seconds: lots\nrandom junk line\n"
    with pytest.raises(ScriptError) as e:
        parse_script(text)
    msg = str(e.value)
    assert "line 4" in msg and "line 5" in msg and "no '- [caption]'" in msg


def test_spec_hash_changes_only_on_edit():
    a, b = _sample(), _sample()
    assert a.scenes[0].spec_hash() == b.scenes[0].spec_hash()
    b.scenes[0].captions[0].text = "changed"
    assert a.scenes[0].spec_hash() != b.scenes[0].spec_hash()
    assert a.scenes[1].spec_hash() == b.scenes[1].spec_hash()
