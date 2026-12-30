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


def test_a_jpg_from_another_program_is_current_again_after_a_full_reset(tmp_path, monkeypatch):
    """No .recipe.json beside it (ON1 etc.): nothing to compare with, so clearing everything here settles it."""
    from fastapi.testclient import TestClient
    from PIL import Image
    from filmlook import edits, engine, server
    from filmlook.library import db, drives, scan
    monkeypatch.setattr(db, "LIBRARY_DIR", tmp_path / "lib")
    monkeypatch.setattr(drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(drives, "online_mounts", lambda con: {1: drives._mount_point(tmp_path)})
    monkeypatch.setattr(edits, "_local", type(edits._local)())
    monkeypatch.setattr(engine, "CACHE_DIR", tmp_path / "cache")
    shoot = tmp_path / "photos" / "2025 01 01 Test"
    shoot.mkdir(parents=True)
    raw, jpg = shoot / "A.dng", shoot / "A-IG.jpg"
    raw.write_bytes(b"raw-a" * 1000)
    Image.new("RGB", (60, 40), (120, 80, 40)).save(jpg)
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    con = db.connect()
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    monkeypatch.setattr(server, "_photo", lambda name: raw)
    monkeypatch.setattr(server.raw, "full_size", lambda p: (60, 40))
    monkeypatch.setattr(server._lib(), "refresh_later", lambda p: None)
    c = TestClient(server.app)
    grade = lambda look, **adj: c.post("/api/grade", json={"name": "A", "look": look, "adjust": adj}).json()["stale"]
    crop = lambda g: c.post("/api/edit", json={"name": "A", "geometry": g}).json()["stale"]
    assert grade("leica-m9", exposure=0.3) is True
    assert crop({"angle": -0.71}) is True
    assert grade("leica-m9") is True                      # Reset: sliders only; the look and crop are still there
    assert grade("neutral") is True                       # the crop still differs
    back = c.get("/api/export_grade", params={"name": "A"}).json()
    assert back["outside"] and back["look"] == "neutral" and geometry.is_identity(back["geometry"])
    assert crop(back["geometry"]) is False
    assert edits.stale_names([raw]) == [] and edits.get_grade(raw) is None
    exported_side = _side("leica-m9", {})                 # the same reset with a Pyro Lab export: the JPG still differs
    jpg.with_suffix(".recipe.json").write_text(json.dumps(exported_side))
    assert grade("neutral") is True


# --- Grade → Open recipe -----------------------------------------------------------------------------------------
PROOF = {**ADJ, "masks": [{"kind": "radial", "invert": False, "exposure": 0.3, "cx": 0.4, "cy": 0.5, "rx": 0.2, "ry": 0.2, "feather": 0.5},
                          {"kind": "brush", "id": "0123456789abcdef", "exposure": 0.2}]}


def _recipe_file(photo=None):
    side = _side("tri-x-gold", PROOF, {"crop": [0.1, 0.1, 0.8, 0.8]}, with_grade=True)
    if photo:
        side["grade"]["photo"] = photo
    return side


def test_open_recipe_gives_look_sliders_masks_and_crop():
    r = exported.open_recipe(_recipe_file("L1000123.DNG"), "anything.recipe.json", "L1000123.DNG")
    assert r["look"] == "tri-x-gold" and r["adjust"] == PROOF and r["geometry"]["crop"] == [0.1, 0.1, 0.8, 0.8]
    assert r["other"] is None and r["look_changed"] is False
    assert exported.open_recipe(_recipe_file(), "L1000123-quiet.recipe.json", "L1000123.DNG")["other"] is None      # one saved beside an export


def test_open_recipe_says_when_it_is_for_another_photo():
    r = exported.open_recipe(_recipe_file("L1000123.DNG"), "L1000123-quiet.recipe.json", "L1000999.DNG")
    assert r["other"] == "L1000123.DNG" and [m["kind"] for m in r["adjust"]["masks"]] == ["radial"]      # paintings stay with their photo


def test_open_recipe_says_when_the_look_changed():
    side = _recipe_file("A.DNG")
    side["tone"]["pivot"] = 0.31
    assert exported.open_recipe(side, "a.recipe.json", "A.DNG")["look_changed"] is True


def test_open_recipe_refuses_other_files_in_plain_words():
    import pytest
    missing = _recipe_file("A.DNG")
    missing["grade"]["look"] = "not-here"
    for bad, words in [({"hello": 1}, "isn't a"), (missing, "isn't in this Pyro Lab"),
                       ({"grade": {"look": "tri-x-gold", "adjust": [1]}}, "damaged"),
                       ({"grade": {"look": "tri-x-gold", "adjust": {}}, "geometry": {"crop": ["x", 0, 1, 1]}}, "damaged")]:
        with pytest.raises(ValueError, match=words):
            exported.open_recipe(bad, "x.json", "A.DNG")
