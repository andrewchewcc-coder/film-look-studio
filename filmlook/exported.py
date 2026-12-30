"""What a photo's exported JPG was made with, and whether your grade + crop still match it.

Every export writes `<jpg>.recipe.json` beside the JPG: the full recipe, the crop (`geometry`) and, from 0.1.2 on,
the Grade settings themselves (`grade`: look + sliders). From that:
  * `matches(...)`  — your current grade and crop make exactly that JPG again (then it isn't "out of date",
                      however often you changed things in between);
  * `open_recipe(...)` — any such file opened by hand (Grade → Open recipe; Pyro Proof makes them too), for one photo;
  * `grade_of(...)` — the look + sliders to go back to; for exports made before `grade` was saved, worked
                      out backwards from the recipe and used only if it rebuilds that recipe exactly.
Only reads the sidecar; never writes next to photos.
"""
import json
from pathlib import Path

from . import geometry, recipes

_SKIP = {"geometry", "grade"}


def _num(x):
    return round(float(x), 5)


def _canon(v):
    """Comparable form: floats rounded, ints and floats alike, lists and tuples alike."""
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return _num(v)
    if isinstance(v, dict):
        return {k: _canon(x) for k, x in sorted(v.items()) if k not in _SKIP}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    return v


def _drop_empty(d):
    """Treat a missing key and an empty / all-zero one as the same (e.g. user_hsl {} vs none)."""
    if isinstance(d, dict):
        out = {}
        for k, v in d.items():
            v = _drop_empty(v)
            if v in ({}, [], None):
                continue
            out[k] = v
        return out
    return d


def same_recipe(a, b):
    return _drop_empty(_canon(a)) == _drop_empty(_canon(b))


def same_geometry(a, b):
    return _canon(geometry.normalise(a)) == _canon(geometry.normalise(b))


def sidecar(jpg):
    """The recipe saved beside an exported JPG, or None."""
    try:
        return json.loads(Path(jpg).with_suffix(".recipe.json").read_text())
    except (OSError, ValueError):
        return None


def matches(side, recipe, geom):
    """Do this recipe and crop make the exported JPG this sidecar describes?"""
    if not side:
        return False
    return same_recipe(side, recipe) and same_geometry(side.get("geometry"), geom)


def _look_id(side):
    if side.get("grade", {}).get("look"):
        return side["grade"]["look"]
    name = side.get("name")
    for look in recipes.list_looks():
        if look["name"] == name:
            return look["id"]
    return "neutral" if name in (None, "Neutral") else None


def _invert(look, side):
    """The Grade sliders that turn `look` into the recipe `side` (before checking)."""
    L, S = look, side
    lt, st, lc, sc = L.get("tone", {}), S.get("tone", {}), L.get("color", {}), S.get("color", {})
    adj = {
        "strength": S.get("strength", 1.0),
        "exposure": S.get("exposure", 0.0) - L.get("exposure", 0.0),
        "warmth": sc.get("temp", 0.0) - lc.get("temp", 0.0),
        "tint": sc.get("tint", 0.0) - lc.get("tint", 0.0),
        "contrast": st.get("contrast", 1.0) / (lt.get("contrast", 1.0) or 1.0) - 1,
        "highlights": st.get("highlights", 0.0) - lt.get("highlights", 0.0),
        "shadows": st.get("shadows", 0.0) - lt.get("shadows", 0.0),
        "whites": st.get("white", 1.0) - lt.get("white", 1.0),
        "blacks": st.get("black", 0.0) - lt.get("black", 0.0),
        "saturation": sc.get("saturation", 1.0) / (lc.get("saturation", 1.0) or 1.0) - 1,
        "grain": S.get("grain", {}).get("amount", 0.0) - L.get("grain", {}).get("amount", 0.0),
        "vignette": S.get("vignette", {}).get("amount", 0.0) - L.get("vignette", {}).get("amount", 0.0),
    }
    ld, sd = L.get("detail") or {}, S.get("detail") or {}
    for k in ("noise", "color_noise", "sharpen"):
        adj[k] = sd.get(k, 0.0) - ld.get(k, 0.0)
    ls = [z.get("amount", 0.0) for z in (lc.get("split") or {}).values()]
    ss = [z.get("amount", 0.0) for z in (sc.get("split") or {}).values()]
    adj["tone"] = (ss[0] / ls[0] - 1) if ls and ss and ls[0] else 0.0
    adj = {k: round(v, 4) for k, v in adj.items()}
    if st.get("user_curve"):
        adj["curve"] = st["user_curve"]
    hsl = {}
    for band, v in (sc.get("user_hsl") or {}).items():
        base = (lc.get("user_hsl") or {}).get(band) or {}
        hsl[band] = {k: round(v.get(k, 0.0) - base.get(k, 0.0), 4) for k in ("hue", "sat", "lum")}
    adj["hsl"] = hsl
    adj["masks"] = S.get("masks") or []
    return adj


def grade_of(side):
    """{"look", "adjust"} that remakes this export's recipe, or None if it can't be told for sure."""
    if not side:
        return None
    if isinstance(side.get("grade"), dict) and side["grade"].get("look"):
        return {"look": side["grade"]["look"], "adjust": side["grade"].get("adjust") or {}}
    look_id = _look_id(side)
    if not look_id:
        return None
    try:
        look = recipes.load_look(look_id)
    except KeyError:
        return None
    adj = _invert(look, side)
    if not same_recipe(recipes.apply_adjust(look, adj), side):
        return None
    return {"look": look_id, "adjust": adj}


def open_recipe(side, file_name, photo_name):
    """A .recipe.json chosen by hand for this photo: {"look", "adjust", "geometry", "other", "look_changed"}.

    other: the photo it was made for, if that seems to be a different one (an import may also have renamed it, so
    the page asks rather than refuses). Paintings fit only their own photo, so they are left out then.
    look_changed: the look isn't quite the one the recipe was made with. Raises ValueError with a reason to show."""
    if not isinstance(side, dict) or not (isinstance(side.get("grade"), dict) or isinstance(side.get("tone"), dict)):
        raise ValueError(f"{file_name} isn't a Pyro Lab or Pyro Proof recipe.")
    try:
        g = grade_of(side)
        if g is None:
            raise ValueError("This recipe was made with a look that has changed or isn't in this Pyro Lab.")
        try:
            look = recipes.load_look(g["look"])
        except KeyError:
            raise ValueError(f"This recipe uses the look “{side.get('name') or g['look']}”, which isn't in this Pyro Lab.") from None
        made_for = (side.get("grade") or {}).get("photo")
        stem = Path(photo_name).stem.lower()
        same = Path(str(made_for)).stem.lower() == stem if made_for else file_name.lower().startswith(stem)
        adjust = dict(g["adjust"])
        if not same:
            adjust["masks"] = [m for m in adjust.get("masks") or [] if m.get("kind") != "brush"]
        try:
            changed, geom = not same_recipe(recipes.apply_adjust(look, g["adjust"]), side), geometry.normalise(side.get("geometry"))
        except ValueError:                             # words where numbers belong
            raise TypeError from None
        return {"look": g["look"], "adjust": adjust, "geometry": geom,
                "other": None if same else str(made_for or file_name), "look_changed": changed}
    except (TypeError, AttributeError, KeyError, IndexError):
        raise ValueError(f"{file_name} is damaged, so it can't be used.") from None
