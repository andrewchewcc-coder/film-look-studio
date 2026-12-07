"""Back to the exported version, and "edited since export" by content (not just time)."""
import json

from filmlook import exported, geometry, recipes


def _side(look, adj, geom=None, with_grade=False):
    r = recipes.apply_adjust(recipes.load_look(look), adj)
    side = json.loads(json.dumps({**r, "geometry": geometry.normalise(geom)}))   # as written to .recipe.json
    if with_grade:
        side["grade"] = {"look": look, "adjust": adj}
    return side


ADJ = {"strength": 0.8, "exposure": 0.2, "contrast": 0.1, "whites": 0.11, "blacks": -0.05, "warmth": 3, "saturation": -0.2,
       "grain": 0.1, "vignette": 0.15, "sharpen": 0.3, "curve": [[0, 0.1], [0.2, 0.22], [1, 1]],
       "hsl": {"blue": {"hue": -10, "sat": 0.2, "lum": 0}}}


def test_old_exports_are_worked_out_backwards_exactly():
    for look in [l["id"] for l in recipes.list_looks() if not l["user"]][:6] + ["neutral"]:
        side = _side(look, ADJ)
        g = exported.grade_of(side)
        assert g and g["look"] == look, look
        assert exported.same_recipe(recipes.apply_adjust(recipes.load_look(g["look"]), g["adjust"]), side)


def test_new_exports_keep_the_grade_itself():
    side = _side("tri-x-gold", ADJ, with_grade=True)
    assert exported.grade_of(side) == {"look": "tri-x-gold", "adjust": ADJ}


def test_a_changed_look_is_not_guessed():
    side = _side("tri-x-gold", ADJ)
    side["tone"]["pivot"] = 0.31                        # something the sliders can't make: the look changed since
    assert exported.grade_of(side) is None


def test_matches_needs_the_same_grade_and_crop():
    geom = {"angle": 0.18, "crop": [0.02, 0, 0.95, 0.95]}
    side = _side("martin-parr", ADJ, geom)
    look = recipes.load_look("martin-parr")
    assert exported.matches(side, recipes.apply_adjust(look, ADJ), geom)
    assert not exported.matches(side, recipes.apply_adjust(look, {**ADJ, "contrast": 0}), geom)     # reset to zero
    assert not exported.matches(side, recipes.apply_adjust(look, ADJ), {**geom, "angle": 0.5})     # other crop
    assert not exported.matches(None, look, geom)
