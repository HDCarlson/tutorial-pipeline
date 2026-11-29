from pipeline.models import CaptionBeat, SceneSpec, Storyboard
from pipeline.thumbnail import pick_equation


def _scene(math):
    return SceneSpec(title="t", learning_goal="g", visual_plan="v", est_seconds=10, math=math,
                     captions=[CaptionBeat(text="a caption", visual_cue="c")])


def test_pick_equation_prefers_central_result():
    sb = Storyboard(title="T", summary="s", scenes=[
        _scene(["x^2 + y^2 = 1"]), _scene(["x", r"\begin{bmatrix}1\end{bmatrix}", r"F(s) = \int_0^\infty e^{-st} f(t)\,dt"])])
    assert pick_equation(sb).startswith("F(s)")
    assert pick_equation(Storyboard(title="T", summary="s", scenes=[_scene([])])) == ""
