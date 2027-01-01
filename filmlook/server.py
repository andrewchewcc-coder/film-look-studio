"""Local browser app. Binds to 127.0.0.1 only; photos never leave your Mac."""
import json
import tempfile
import shutil
import threading
import uuid
import webbrowser
from pathlib import Path, PurePath

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from PIL import Image, ImageOps
from pydantic import BaseModel

from . import APP_NAME, __version__
from . import appsettings, edits, engine, geometry, lut, pipeline, raw, recipes, reference, trial

STATIC = Path(__file__).parent / "static"
app = FastAPI(title=APP_NAME, version=__version__)
state = {"folder": None, "collection": None}   # collection: {"label", "paths"} (e.g. cull picks)
jobs = {}
_thumbs = {}


@app.middleware("http")
async def _trial_door(request: Request, call_next):
    """The trial version refuses everything that would write outside its own library copy (trial.py)."""
    if trial.blocked(request.method, request.url.path):
        return JSONResponse({"detail": trial.MESSAGE}, status_code=403)
    return await call_next(request)


def _photos():
    if state["collection"]:
        return [p for p in state["collection"]["paths"] if p.exists()]
    folder = state["folder"]
    try:
        return raw.list_images(folder) if folder else []
    except OSError:  # folder's drive was unplugged
        return []


def _photo(name):
    for p in _photos():
        if p.name == name:
            return p
    raise HTTPException(404, f"photo '{name}' not in the open folder")


def _recipe(look, adjust):
    try:
        r = recipes.load_look(look)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return recipes.apply_adjust(r, json.loads(adjust) if isinstance(adjust, str) else adjust)


def _jpeg(img, quality=88):
    return Response(engine.jpeg_bytes(img, quality), media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
def index():
    return (STATIC / "index.html").read_text()


# Pictures of a photo can change under the same address (re-exported, re-cropped): the window asks each time
# whether its copy is still current (a quick "not modified" when it is) instead of keeping it for a day.
_RECHECK = {"Cache-Control": "no-cache"}


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@app.get("/api/state")
def get_state():
    coll = state["collection"]
    return {"folder": str(state["folder"]) if state["folder"] and not coll else "",
            "collection": coll["label"] if coll else None,
            "photos": [p.name for p in _photos()], "looks": recipes.list_looks(),
            "edited": edits.edited_names(_photos()), "exported": edits.exported_names(_photos()),
            "marks": edits.marked_names(_photos()), "stale": edits.stale_names(_photos())}


class FolderIn(BaseModel):
    folder: str


def _exact_or_trimmed(text):
    """Folder names can end in a space ("2026 03 20 Fire Dragon Festival "): use the path as
    given if it exists, and only fall back to trimming spaces/quotes (pasted paths)."""
    exact = Path(text).expanduser()
    return exact if exact.exists() else Path(text.strip().strip("'\"")).expanduser()


@app.post("/api/folder")
def set_folder(body: FolderIn):
    folder = _exact_or_trimmed(body.folder)
    if not folder.is_dir():
        raise HTTPException(400, f"not a folder: {folder}")
    state["folder"] = folder.resolve()
    state["collection"] = None
    return get_state()


@app.get("/api/thumb")
def thumb(name: str):
    p = _photo(name)
    g = edits.get(p)
    k = (p, geometry.key(g))
    if k not in _thumbs:
        _thumbs[k] = engine.jpeg_bytes(engine.render_preview(p, recipes.load_look(None), edge=360, geom=g), 80)
    return Response(_thumbs[k], media_type="image/jpeg", headers={"Cache-Control": "no-store"})


_camera_jpgs = {}


def _camera_jpg(p):
    """The camera's own JPG saved beside this RAW (RAW + JPG mode), or None. Read only."""
    if not raw.is_raw(p):
        return None
    from .library import pairing, scan
    for q in p.parent.iterdir():
        if q.stem != p.stem or not raw.is_jpeg(q) or q.name.startswith("."):
            continue
        key = (str(q), q.stat().st_mtime)
        if key not in _camera_jpgs:
            x = scan.read_exif([q]).get(str(q), {})
            _camera_jpgs[key] = pairing.is_camera_jpg({"rel_path": q.name, "kind": "jpg",
                                                       "capture_time": scan._capture_time(x),
                                                       "exif": json.dumps(scan._exif_fields(x))})
        if _camera_jpgs[key]:
            return q
    return None


@app.get("/api/camera_jpg")
def camera_jpg(name: str):
    """Does this photo have the camera's own JPG beside it? (Grade's Hold: camera JPG.)"""
    try:
        q = _camera_jpg(_photo(name))
    except OSError:
        q = None
    return {"found": bool(q), "file": q.name if q else None}


@app.get("/api/render")
def render(name: str, look: str = "neutral", adjust: str = "{}", edge: int = 1400, crop: str = "saved",
           turn: str = "", source: str = ""):
    """crop=saved applies the stored crop/straighten; crop=none shows the whole frame (before
    view); crop=turn applies only flips / 90-degree turns (given in `turn` as JSON, else the
    stored ones) — the crop screen draws rotation and the crop box itself.
    source=camera shows the camera's own JPG instead, as shot (no look), with this photo's crop."""
    p = _photo(name)
    if source == "camera":
        q = _camera_jpg(p)
        if not q:
            raise HTTPException(404, "no camera JPG beside this photo")
        g = edits.get(p) if crop == "saved" else None
        return _jpeg(engine.render_preview(q, _recipe("neutral", "{}"), edge=min(edge, engine.PREVIEW_EDGE), geom=g))
    if crop == "saved":
        g = edits.get(p)
    elif crop == "turn":
        t = json.loads(turn) if turn else edits.get(p)
        g = {"rot90": t.get("rot90", 0), "flip_h": t.get("flip_h", False), "flip_v": t.get("flip_v", False),
             "perspective": t.get("perspective")}
    else:
        g = None
    return _jpeg(engine.render_preview(p, _recipe(look, adjust), edge=min(edge, engine.PREVIEW_EDGE), geom=g))


@app.get("/api/mask_info")
def mask_info(name: str, kind: str):
    """Find (once, then cached) this photo's subject / people / sky mask; how much of the frame it covers."""
    from . import masks
    if kind not in masks.KINDS:
        raise HTTPException(400, "unknown mask")
    cov = masks.coverage(_photo(name), kind)
    return {"kind": kind, "coverage": round(cov, 4), "found": cov > 0.002}


@app.get("/api/mask_overlay")
def mask_overlay(name: str, kind: str, invert: bool = False, width: int = 1600):
    """The mask in red over the photo (with its crop), for Grade's Show."""
    from . import masks
    import io
    p = _photo(name)
    buf = io.BytesIO()
    masks.overlay(p, kind, edits.get(p), max(64, min(width, 2400)), invert).save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@app.post("/api/brush")
async def brush_save(request: Request):
    """Grade → Masks → Brush: keep the painted mask (a PNG the page drew); returns its short id. It lives
    in the library folder, never next to the photo."""
    from . import masks
    data = await request.body()
    if not data or len(data) > 12_000_000:
        raise HTTPException(400, "empty or too big")
    try:
        return {"id": masks.save_brush(data)}
    except Exception:
        raise HTTPException(400, "not a picture")


@app.get("/api/brush/{bid}.png")
def brush_get(bid: str, name: str = "", g: str = ""):
    """The painted mask. With name + g (the crop it was painted under), as it lies on that photo's current crop."""
    from . import masks
    f = masks.brush_file(bid)
    if f is None:
        raise HTTPException(404, "no such brush mask")
    try:
        mg = json.loads(g) if g else None
    except ValueError:
        mg = None
    if name and isinstance(mg, dict):
        p = _photo(name)
        cur = edits.get(p)
        if not geometry.same(mg, cur):
            im = masks.brush_view(bid, mg, cur, raw.full_size(p))
            return Response(_png(im), media_type="image/png", headers={"Cache-Control": "no-store"})
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "max-age=31536000"})


def _png(im):
    import io
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


class RefitIn(BaseModel):
    name: str
    masks: list
    old: dict | None = None


@app.post("/api/masks/refit")
def masks_refit(body: RefitIn):
    """After a crop / straighten change: gradients moved to stay on the same part of the photo."""
    from . import masks
    p = _photo(body.name)
    return {"masks": masks.refit(body.masks, body.old or {}, edits.get(p), raw.full_size(p))}


class GradeAiIn(BaseModel):
    name: str
    request: str
    look: str = "neutral"
    adjust: dict = {}


@app.post("/api/grade_ai")
def grade_ai(body: GradeAiIn):
    """Grade in plain English: Claude's settings for the request (the page applies them; Undo goes back)."""
    from . import grade_ai as g
    try:
        return g.suggest(_photo(body.name), body.request, body.look, body.adjust)
    except (ValueError, PermissionError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/auto_straighten")
def auto_straighten(name: str, turn: str = "{}"):
    """How much to rotate this photo so its verticals stand straight (`straighten.estimate`), measured
    on the photo with its flips / 90-degree turns but no fine rotation. sure=False: not enough lines."""
    from . import straighten
    t = json.loads(turn or "{}")
    g = {"rot90": t.get("rot90", 0), "flip_h": t.get("flip_h", False), "flip_v": t.get("flip_v", False),
             "perspective": t.get("perspective")}
    img = engine.render_preview(_photo(name), _recipe("neutral", "{}"), edge=straighten.WORK_EDGE, geom=g)
    import numpy as np
    angle, conf = straighten.estimate(np.asarray(img, np.float32) / 255)
    return {"angle": angle, "confidence": conf, "sure": angle is not None and conf >= straighten.SURE}


@app.get("/api/auto_perspective")
def auto_perspective(name: str, turn: str = "{}"):
    """Vertical perspective (and the fine angle) that stand converging verticals up straight: measured on the
    photo with its flips / 90-degree turns only, then checked once on the corrected photo and nudged.
    sure=False: not enough lines spread across the frame."""
    from . import straighten
    import numpy as np
    t = json.loads(turn or "{}")
    p = _photo(name)
    base = {"rot90": t.get("rot90", 0), "flip_h": t.get("flip_h", False), "flip_v": t.get("flip_v", False)}
    keep_h = (t.get("perspective") or {}).get("h") or 0

    def measure(v):
        g = dict(base, perspective={"v": v, "h": keep_h} if (v or keep_h) else None)
        img = np.asarray(engine.render_preview(p, _recipe("neutral", "{}"), edge=straighten.WORK_EDGE, geom=g), np.float32) / 255
        return straighten.keystone(img), img.shape[1], img.shape[0]

    (k, tilt, conf), w, h = measure(0)
    if k is None:
        return {"v": None, "angle": None, "confidence": 0, "sure": False}
    v = straighten.vertical_slider(k, w, h, geometry.PERSP_K)
    sure = conf >= straighten.SURE and abs(v) <= 100   # beyond the slider: not a building looked up at
    v = max(-100.0, min(100.0, v))
    if sure and abs(v) >= 3:                           # check on the corrected photo and nudge what's left
        (k2, tilt2, conf2), w, h = measure(round(v))
        if k2 is None or abs(k2) > max(0.5, 0.5 * abs(k)):
            sure = False                               # the lines didn't straighten (e.g. shot straight up)
        else:
            v = max(-100.0, min(100.0, v + straighten.vertical_slider(k2, w, h, geometry.PERSP_K)))
            tilt = tilt2
    v = int(round(v))
    return {"v": v, "angle": tilt, "confidence": conf, "sure": sure}


_warm_queue = []
_warm_lock = threading.Lock()


class WarmIn(BaseModel):
    names: list[str]


@app.post("/api/warm")
def warm(body: WarmIn):
    """Decode the next photos in the background, so clicking them shows the preview at once."""
    paths = []
    for n in body.names[:4]:
        try:
            paths.append(_photo(n))
        except HTTPException:
            pass
    with _warm_lock:
        _warm_queue[:] = paths                # only the latest request matters
        start = not getattr(warm, "running", False)
        warm.running = True
    if start:
        def work():
            while True:
                with _warm_lock:
                    if not _warm_queue:
                        warm.running = False
                        return
                    p = _warm_queue.pop(0)
                try:
                    engine.preview_linear(p)
                except Exception:
                    pass
        threading.Thread(target=work, daemon=True).start()
    return {"ok": True}


class WarmFullIn(BaseModel):
    name: str


@app.post("/api/warm_full")
def warm_full(body: WarmFullIn):
    """Prepare the full-size image of the photo you're looking at, so 100% zoom is ready."""
    p = _photo(body.name)
    threading.Thread(target=lambda: engine.warm_full(p, edits.get(p)), daemon=True).start()
    return {"ok": True}


class CopyRatioIn(BaseModel):
    source: str
    names: list[str]


@app.post("/api/edit/copy-ratio")
def copy_ratio(body: CopyRatioIn):
    """Give each named photo the source photo's crop ratio (largest centred crop)."""
    src = _photo(body.source)
    g = edits.get(src)
    if not g["crop"]:
        raise HTTPException(400, "Crop this photo first, then copy its ratio.")
    w, h = raw.full_size(src)
    ow, oh = geometry.output_size(w, h, g)
    done = []
    for name in body.names:
        if name == body.source:
            continue
        p = _photo(name)
        pw, ph = raw.full_size(p)
        edits.put(p, geometry.with_ratio(edits.get(p), pw, ph, ow / oh, g["aspect"]))
        _lib().refresh_later(p)
        done.append(name)
    return {"updated": done, "ratio": f"{g['aspect']}" if g["aspect"] not in ("free", "original") else f"{ow}:{oh}"}


@app.get("/api/render_region")
def render_region(name: str, look: str = "neutral", adjust: str = "{}", x: float = 0, y: float = 0,
                  w: float = 1, h: float = 1, out_w: int = 1200):
    """A sharp tile of the graded, cropped frame for zooming (box as fractions of the frame)."""
    p = _photo(name)
    img = engine.render_region(p, _recipe(look, adjust), edits.get(p), [x, y, w, h], min(max(out_w, 16), 3000))
    return _jpeg(img, 90)


@app.get("/api/edit")
def get_edit(name: str):
    p = _photo(name)
    w, h = raw.full_size(p)
    return {"geometry": edits.get(p), "full_size": [w, h], "grade": edits.get_grade(p)}


class GradeIn(BaseModel):
    name: str
    look: str = "neutral"
    adjust: dict = {}


def _export_side(p):
    """(newest full-size exported JPG of this photo file, its recipe sidecar) or (None, None)."""
    from . import exported
    from .library import essay
    try:
        con, drive_id, rel = edits._where(p)
    except (OSError, ValueError):
        return None, None
    row = con.execute("SELECT photo_id FROM files WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone()
    jpg = essay.full_export(con, row[0]) if row and row[0] else None
    return (jpg, exported.sidecar(jpg)) if jpg else (None, None)


def _settle(p):
    """After a grade or crop change: if they now make the exported JPG exactly again, it's up to date.
    Returns whether the JPG is out of date (None = never exported)."""
    from . import exported
    jpg, side = _export_side(p)
    if jpg is None:
        return None
    if side is None and geometry.is_identity(edits.get(p)):
        g = edits.get_grade(p)             # JPG made in another program: with nothing set here, it is the version
        if g is None or edits.is_plain(g["look"], g["adjust"]):
            edits.put_grade(p, "neutral", {})      # (also drops a remembered plain grade)
            return False
    if exported.matches(side, _saved_recipe(p), edits.get(p)):
        edits.settle_to_export(p, jpg.stat().st_mtime)
        return False
    if not edits.stale_names([p]):
        edits.keep_plain_grade(p)          # set back to plain (no record any more): still not what the JPG shows
    return True


@app.post("/api/grade")
def put_grade(body: GradeIn):
    """Remember this photo's look and sliders (the Grade tab saves as you work)."""
    p = _photo(body.name)
    g = edits.put_grade(p, body.look, body.adjust)
    return {"grade": g, "stale": _settle(p)}


@app.get("/api/export_grade")
def export_grade(name: str):
    """The look, sliders and crop this photo's exported JPG was made with ("Back to exported version")."""
    from . import exported
    p = _photo(name)
    jpg, side = _export_side(p)
    if jpg is None:
        raise HTTPException(404, "This photo hasn't been exported yet.")
    if side is None:                       # made in another program: going back = nothing set here
        return {"look": "neutral", "adjust": {}, "geometry": geometry.normalise(None), "file": jpg.name, "outside": True}
    g = exported.grade_of(side)
    if g is None:
        raise HTTPException(409, "This JPG was made with a look that has changed since, so its exact settings "
                                 "can't be worked out. Its look and crop are kept in the .recipe.json beside it.")
    return {**g, "geometry": geometry.normalise(side.get("geometry")), "file": jpg.name}


class OpenRecipeIn(BaseModel):
    name: str
    file: str
    recipe: dict


@app.post("/api/open_recipe")
def open_recipe(body: OpenRecipeIn):
    """What a .recipe.json chosen in Grade → Open recipe would set on this photo. Saves nothing: the page asks, then
    saves the crop and grade the usual way."""
    from . import exported
    try:
        return exported.open_recipe(body.recipe, body.file, _photo(body.name).name)
    except ValueError as e:
        raise HTTPException(400, str(e))


class GradeCopyIn(BaseModel):
    names: list[str]
    look: str = "neutral"
    adjust: dict = {}


@app.post("/api/grade/copy")
def copy_grade(body: GradeCopyIn):
    """Give the ticked photos this grade (their own crops are kept)."""
    for n in body.names:
        edits.put_grade(_photo(n), body.look, body.adjust)
        _settle(_photo(n))
    return {"copied": len(body.names), "edited": get_state()["edited"]}


def _saved_recipe(p, look=None, adjust=None):
    """A photo's own remembered grade, else the look/adjust given (a deleted look falls back to neutral)."""
    g = edits.get_grade(p)
    look, adjust = (g["look"], g["adjust"]) if g else (look or "neutral", adjust or {})
    try:
        return _recipe(look, adjust)
    except HTTPException:
        return _recipe("neutral", adjust)


class EditIn(BaseModel):
    name: str
    geometry: dict | None = None


@app.post("/api/edit")
def put_edit(body: EditIn):
    p = _photo(body.name)
    g = edits.put(p, body.geometry)
    _lib().refresh_later(p)            # library thumbnail + search data follow the crop
    w, h = raw.full_size(p)
    return {"geometry": g, "full_size": [w, h], "output_size": geometry.output_size(w, h, g), "stale": _settle(p)}


class ExportIn(BaseModel):
    names: list[str]
    look: str = "neutral"
    adjust: dict = {}
    quality: int | None = None  # default: Settings → export quality
    own: bool = False          # each photo with its own remembered grade (batch export)


@app.post("/api/export")
def export(body: ExportIn):
    from . import appsettings
    body.quality = body.quality or int(appsettings.load()["export_quality"])
    recipe = _recipe(body.look, body.adjust)
    files = [_photo(n) for n in body.names]
    recipes_for = {p: (_saved_recipe(p, body.look, body.adjust) if body.own else recipe) for p in files}
    grade_for = {p: ((edits.get_grade(p) or {"look": body.look, "adjust": body.adjust}) if body.own
                     else {"look": body.look, "adjust": body.adjust}) for p in files}
    job_id = uuid.uuid4().hex[:8]
    jobs[job_id] = {"total": len(files), "done": 0, "current": "", "outputs": [], "error": None,
                    "kind": "export", "label": f"Exporting {len(files)} photo(s)", "finished": False, "cancel": False}

    def work():
        job = jobs[job_id]
        try:
            for p in files:
                job["current"] = p.name
                job["outputs"].append(str(engine.export(p, recipes_for[p], quality=body.quality, geom=edits.get(p),
                                                          grade=grade_for[p])))
                job["done"] += 1
        except Exception as e:  # report to the UI instead of dying silently
            job["error"] = str(e)
        job["current"] = ""
        job["finished"] = True
        try:
            _lib().start_scan()           # quick: only the new exports are read; marks them graded
        except Exception:
            pass

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "unknown job")
    return jobs[job_id]


class SaveIn(BaseModel):
    name: str
    look: str = "neutral"
    adjust: dict = {}


@app.post("/api/looks")
def save_look(body: SaveIn):
    if not body.name.strip():
        raise HTTPException(400, "give the look a name")
    r = _recipe(body.look, body.adjust)
    r["name"] = body.name.strip()
    r["description"] = f"Your tweak of {recipes.load_look(body.look)['name']}"
    path = recipes.save_user_look(body.name, r)
    return {"id": path.stem, "looks": recipes.list_looks()}


@app.post("/api/reference")
async def from_reference(image: UploadFile = File(...), name: str = Form(...), base: str = Form("")):
    suffix = Path(image.filename or "ref.jpg").suffix or ".jpg"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await image.read())
    try:
        look_id, _ = reference.make_look(tmp.name, name.strip() or "Reference match",
                                         base_look=base if base and base != "neutral" else None,
                                         label=image.filename)
    except Exception as e:
        raise HTTPException(400, f"couldn't read that image: {e}")
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return {"id": look_id, "looks": recipes.list_looks()}


@app.get("/api/lut")
def get_lut(look: str = "neutral", adjust: str = "{}", name: str = ""):
    recipe = _recipe(look, adjust)
    match_src = None
    if recipe.get("match") and name:
        p = _photo(name)
        lin, gain = engine.preview_linear(p)
        match_src = pipeline.match_source_stats(lin, recipe, gain, raw.is_display_referred(p))
    fname = f"{recipes.slug(recipe.get('name', 'look'))}.cube"
    out = Path(tempfile.gettempdir()) / fname
    lut.write_cube(recipe, out, match_src=match_src)
    return FileResponse(out, filename=fname, media_type="text/plain")


# --- Library: searchable archive ----------------------------------------------------

def _lib():
    from .library import service
    return service


@app.get("/api/library/state")
def library_state():
    from .library import scan, search
    lib = _lib()
    c = lib.con()
    return {"roots": scan.list_roots(c), "summary": scan.summary(c), "facets": search.facets(c),
            "job": lib.job, "last_scan": scan.last_scan(c)}


class RootIn(BaseModel):
    path: str


@app.get("/api/library/new")
def library_new():
    """New (or changed) shoots on plugged-in drives, for the Library's "new shoot" notice."""
    from .library import scan
    lib = _lib()
    if lib.job["running"]:
        return {"shoots": [], "scanning": True}
    return {"shoots": scan.new_shoots(lib.con()), "scanning": False}


@app.post("/api/library/roots")
def library_add_root(body: RootIn):
    from .library import scan
    try:
        scan.add_root(_lib().con(), str(_exact_or_trimmed(body.path)))
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    return library_state()


@app.delete("/api/library/roots/{root_id}")
def library_remove_root(root_id: int):
    from .library import scan
    if _lib().job["running"]:
        raise HTTPException(409, "Wait for the scan to finish (or pause it) first.")
    scan.remove_root(_lib().con(), root_id)
    return library_state()


@app.get("/api/library/browse")
def library_browse(path: str = ""):
    from .library import scan
    try:
        return scan.browse(path or None)
    except ValueError as e:
        raise HTTPException(400, str(e))


class ScanIn(BaseModel):
    root_ids: list[int] | None = None


@app.post("/api/library/scan")
def library_scan(body: ScanIn = ScanIn()):
    return _lib().start_scan(body.root_ids)


@app.post("/api/library/pause")
def library_pause():
    return _lib().pause()


@app.get("/api/library/search")
def library_search(q: str = "", cats: str = "street,travel", year: str = "", date_from: str = "",
                   date_to: str = "", camera: str = "", graded: str = "", folder_id: int = 0,
                   flag: str = "", stars: int = 0, offset: int = 0, limit: int = 200, order: str = "newest",
                   like: str = "", unlike: str = "", tags: str = "", untagged: int = 0, deleted: int = 0):
    from .library import search, tags as tagdb
    ids = lambda t: [int(x) for x in t.split(",") if x.strip().isdigit()]
    return search.search(_lib().con(), q, limit=min(limit, 3000), offset=offset, order=order,
                         like=ids(like), unlike=ids(unlike),
                         categories=[c for c in cats.split(",") if c] or None, year=year or None,
                         date_from=date_from or None, date_to=date_to or None, camera=camera or None,
                         graded=None if graded == "" else graded if graded in ("edited", "stale") else graded == "1",
                         folder_id=folder_id or None,
                         flag=flag or None, stars=stars or None, tags=tagdb.split(tags), untagged=bool(untagged), deleted=bool(deleted))


# --- import from a memory card (library/importer.py: copies only new files, checked; the card is only read) ---

class ImportIn(BaseModel):
    source: str
    into: str = "auto"
    shoot: str = ""
    folder_t: str = "{YYYY} {MM} {DD} {shoot}"
    name_t: str = "{YY}-{MM}-{DD}-{hh}-{mm}-{ss}"
    per_day: bool = True
    keys: list[str] = []


def _import_settings(b):
    return {"source": b.source, "into": b.into or "auto", "shoot": b.shoot, "folder_t": b.folder_t,
            "name_t": b.name_t, "per_day": b.per_day}


@app.get("/api/import/cards")
def import_cards():
    from .library import importer, scan
    return {"cards": importer.cards(), "roots": [r for r in scan.list_roots(_lib().con()) if r["path"]],
            "name_presets": importer.NAME_PRESETS, "folder_presets": importer.FOLDER_PRESETS,
            "job": importer.job}


@app.post("/api/import/plan")
def import_plan(body: ImportIn):
    from .library import importer
    if not Path(body.source).is_dir():
        raise HTTPException(404, "The card isn't there any more. Put it back in and try again.")
    try:
        return importer.plan(_lib().con(), **_import_settings(body))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _import_after(folders):
    """When the copying is done: the new shoot folders join the Library and get scanned."""
    from .library import importer, service
    c = db_connect()
    try:
        ids = importer.add_to_library(c, folders)
    finally:
        c.close()
    service.start_scan(ids)
    return "scanning"


def db_connect():
    from .library import db
    return db.connect()


@app.post("/api/import/start")
def import_start(body: ImportIn):
    from .library import importer
    try:
        return importer.start(_lib().con(), body.keys, after=_import_after, **_import_settings(body))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/import/state")
def import_state():
    from .library import importer, service
    return {**importer.job, "scan": service.job}


@app.post("/api/import/stop")
def import_stop():
    from .library import importer
    return importer.stop()


@app.post("/api/import/eject")
def import_eject(body: ImportIn):
    from .library import importer
    if importer.job["running"]:
        raise HTTPException(409, "Wait for the import to finish before ejecting the card.")
    try:
        importer.eject(body.source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


_import_thumbs = {}


@app.get("/api/import/thumb")
def import_thumb(path: str):
    """A small picture of a photo on the card (only files of the card being shown)."""
    from .library import importer, scene
    items = importer._listing["items"] or []
    it = next((i for i in items if i["path"] == path), None)
    if not it or it["kind"] == "video":
        raise HTTPException(404, "not on the card")
    key = (path, it["size"])
    if key not in _import_thumbs:
        try:
            im = scene.upright_preview(path, it["kind"])
        except Exception:
            raise HTTPException(404, "no preview")
        im.thumbnail((480, 480), Image.LANCZOS)
        if len(_import_thumbs) > 3000:
            _import_thumbs.clear()
        _import_thumbs[key] = engine.jpeg_bytes(im, 80)
    return Response(_import_thumbs[key], media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


# --- tags: your own keywords on photos (library database only) ------------------------------------

class TagsIn(BaseModel):
    photo_ids: list[int] = []
    tags: list[str] = []


class TagRenameIn(BaseModel):
    old: str
    new: str = ""


@app.get("/api/tags")
def tags_list():
    from .library import tags as tagdb
    return tagdb.all_tags(_lib().con())


@app.post("/api/tags/photos")
def tags_of_photos(body: TagsIn):
    """{photo_id: [tags]} for these photos (e.g. a selection)."""
    from .library import tags as tagdb
    return {str(k): v for k, v in tagdb.for_photos(_lib().con(), body.photo_ids).items()}


@app.post("/api/tags/add")
def tags_add(body: TagsIn):
    from .library import tags as tagdb
    c = _lib().con()
    if not tagdb.split(",".join(body.tags)):
        raise HTTPException(400, "Type a tag first.")
    n = tagdb.add(c, body.photo_ids, body.tags)
    return {"added": n, "tags": tagdb.for_photos(c, body.photo_ids)}


@app.post("/api/tags/remove")
def tags_remove(body: TagsIn):
    from .library import tags as tagdb
    c = _lib().con()
    n = tagdb.remove(c, body.photo_ids, body.tags)
    return {"removed": n, "tags": tagdb.for_photos(c, body.photo_ids)}


@app.post("/api/tags/rename")
def tags_rename(body: TagRenameIn):
    from .library import tags as tagdb
    try:
        return {"tag": tagdb.rename(_lib().con(), body.old, body.new)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/tags/delete")
def tags_delete(body: TagRenameIn):
    from .library import tags as tagdb
    return {"removed": tagdb.delete(_lib().con(), body.old)}


@app.get("/api/library/thumb/{photo_id}")
def library_thumb(photo_id: int):
    from .library import thumbs
    row = _lib().con().execute("SELECT thumb FROM photos WHERE id=?", (photo_id,)).fetchone()
    p = thumbs.path(row["thumb"]) if row and row["thumb"] else None
    if not p or not p.exists():
        raise HTTPException(404, "no thumbnail yet")
    return FileResponse(p, media_type="image/jpeg", headers=_RECHECK)


def _drag_response(src, graded, stem):
    from .library import dragout
    try:
        f = dragout.make(src, graded, stem)
    except Exception as e:
        raise HTTPException(500, f"Couldn't make a copy to drag out: {e}")
    return FileResponse(f, media_type="image/jpeg", filename=f.name, headers={"Cache-Control": "no-store"})


@app.get("/api/library/dragfile/{photo_id}")
def library_dragfile(photo_id: int):
    """A JPG copy of this photo to drag out of the app (never the original: see library/dragout.py)."""
    from .library import dragout
    try:
        return _drag_response(*dragout.source(_lib().con(), photo_id))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ConnectionError as e:
        raise HTTPException(409, str(e))


@app.get("/api/dragfile")
def dragfile(name: str):
    """The same, for a photo of the folder open in Grade."""
    from .library import dragout
    p = _photo(name)
    con, drive_id, rel = edits._where(p)
    row = con.execute("SELECT photo_id FROM files WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone()
    if row and row[0]:
        try:
            return _drag_response(*dragout.source(con, row[0]))
        except (LookupError, ConnectionError):
            pass
    return _drag_response(p, False, p.stem)


@app.get("/api/library/photo/{photo_id}")
def library_photo(photo_id: int):
    from .library import search
    p = search.photo(_lib().con(), photo_id)
    if not p:
        raise HTTPException(404, "unknown photo")
    return p


@app.post("/api/library/open/{photo_id}")
def library_open(photo_id: int):
    """Open a library photo in the grading view (its folder, with it selected)."""
    from .library import search
    p = search.photo(_lib().con(), photo_id)
    if not p:
        raise HTTPException(404, "unknown photo")
    if not p["online"]:
        raise HTTPException(409, f"Drive offline: plug in “{p['drive']}” to open this photo.")
    src = Path(p["path"])
    if not (raw.is_raw(src) or raw.is_jpeg(src)):
        raise HTTPException(415, "This kind of file can't be graded here.")
    set_folder(FolderIn(folder=str(src.parent)))
    return {**get_state(), "select": src.name}


class LibMarkIn(BaseModel):
    flag: str | None = "keep-as-is"
    rating: int | None = -1


@app.post("/api/library/mark/{photo_id}")
def library_mark(photo_id: int, body: LibMarkIn):
    """Pick / reject / unmark and stars from the Library (same marks as Cull and Second look)."""
    from .library import marks
    kw = {}
    if body.flag != "keep-as-is":
        kw["flag"] = body.flag or None
    if body.rating is None or body.rating >= 0:
        kw["rating"] = body.rating or None
    try:
        return marks.set_mark(_lib().con(), photo_id, **kw)
    except ValueError as e:
        raise HTTPException(400, str(e))


class FileMarkIn(LibMarkIn):
    name: str


@app.get("/api/photo_id")
def photo_id(name: str):
    """The library id of a photo of the open folder / collection (to go back to it in the Library)."""
    p = _photo(name)
    con, drive_id, rel = edits._where(p)
    row = con.execute("SELECT photo_id FROM files WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone() if drive_id else None
    if not row or not row[0]:
        raise HTTPException(404, "not in the Library")
    return {"id": row[0]}


@app.post("/api/mark_file")
def mark_file(body: FileMarkIn):
    """The same marks from Grade, for a photo of the open folder (by file name)."""
    p = _photo(body.name)
    con, drive_id, rel = edits._where(p)
    row = con.execute("SELECT photo_id FROM files WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone() if drive_id else None
    if not row or not row[0]:
        raise HTTPException(409, "This photo isn't in the Library yet, so it can't be marked. Scan its folder first.")
    return library_mark(row[0], LibMarkIn(flag=body.flag, rating=body.rating))


@app.get("/api/library/folders")
def library_folders():
    from .library import search
    return search.folder_categories(_lib().con())


class CategoryIn(BaseModel):
    category: str | None = None


@app.post("/api/library/folders/{folder_id}")
def library_set_folder(folder_id: int, body: CategoryIn):
    from .library import search
    try:
        search.set_folder_category(_lib().con(), folder_id, body.category)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


# --- Browse: a shoot like a Finder window ---------------------------------------------------

@app.get("/api/browse/shoots")
def browse_shoots():
    from .library import browse
    return browse.shoots(_lib().con())


@app.get("/api/browse/photos/{folder_id}")
def browse_photos(folder_id: int, filter: str = "all"):
    from .library import browse
    return browse.photos(_lib().con(), folder_id, filter)


@app.get("/api/browse/thumb/{photo_id}")
def browse_thumb(photo_id: int):
    """The graded version's thumbnail when there is one (made once, then cached), else the RAW's."""
    from .library import essay
    kind, path, key = essay.display_source(_lib().con(), photo_id)
    if kind == "graded":
        name = essay._essay_thumb(photo_id, kind, path, key)
        if name:
            return FileResponse(essay.ESSAY_THUMBS / name, media_type="image/jpeg",
                                headers=_RECHECK)
    return library_thumb(photo_id)


@app.get("/api/browse/graded/{photo_id}")
def browse_graded(photo_id: int):
    """The newest graded version, large (cached on the internal disk)."""
    from .library import essay
    kind, path, key = essay.display_source(_lib().con(), photo_id)
    if kind != "graded":
        raise HTTPException(404, "not graded")
    d = _view_file(photo_id).parent / "graded"
    d.mkdir(exist_ok=True)
    import hashlib
    dst = d / f"{photo_id}_{hashlib.sha1(key.encode()).hexdigest()[:10]}.jpg"
    if not dst.exists():
        if path is None or not Path(path).exists():
            return browse_thumb(photo_id)          # drive offline: the small copy
        im = Image.open(path)
        im.draft("RGB", (2400, 2400))       # decode at a reduced size: much faster
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((2400, 2400), Image.LANCZOS)
        tmp = dst.with_name(f"{dst.stem}.{uuid.uuid4().hex[:6]}.tmp")
        im.save(tmp, "JPEG", quality=88)
        tmp.replace(dst)
    return FileResponse(dst, media_type="image/jpeg", headers=_RECHECK)


@app.get("/api/browse/graded_full/{photo_id}")
def browse_graded_full(photo_id: int):
    """The graded JPG itself, full size, for 100% zoom in the Library viewer."""
    from .library import essay
    p = essay.full_export(_lib().con(), photo_id)
    if p:
        return FileResponse(p, media_type="image/jpeg", headers=_RECHECK)
    raise HTTPException(409, "The graded JPG's drive is offline.")


class IdsIn(BaseModel):
    photo_ids: list[int]


@app.post("/api/browse/reveal")
def browse_reveal(body: IdsIn):
    """Open Finder with these photos' files selected (you delete them there; the app never does)."""
    from .library import browse
    paths, offline, exports = browse.reveal_files(_lib().con(), body.photo_ids)
    ok = browse.show_in_finder(paths)
    return {"files": len(paths), "selected": ok, "offline": offline, "exports_left": exports}


@app.post("/api/browse/recheck")
def browse_recheck(body: IdsIn):
    """Which of these photos were deleted in Finder since the last scan (a quick check, no scan)."""
    from .library import browse
    return {"deleted": browse.recheck(_lib().con(), body.photo_ids[:20000])}


@app.post("/api/browse/forget_deleted/{folder_id}")
def browse_forget_deleted(folder_id: int):
    """folder_id 0 = every shoot."""
    from .library import browse
    return {"removed": browse.forget_deleted(_lib().con(), folder_id or None)}


class ForgetIn(BaseModel):
    photo_ids: list[int]
    go: bool = False                        # False: only say what it would take along


@app.post("/api/browse/forget_selected")
def browse_forget_selected(body: ForgetIn):
    """Remove the library records of these photos, if their files really are gone from the drive."""
    from .library import browse
    con = _lib().con()
    return {"removed": browse.forget_selected(con, body.photo_ids)} if body.go else browse.deleted_info(con, photo_ids=body.photo_ids)


@app.get("/api/browse/deleted_count")
def browse_deleted_count(folder_id: int = 0):
    from .library import browse
    return browse.deleted_info(_lib().con(), folder_id or None)


@app.on_event("startup")
def _trim_cache_on_start():
    """Keep the Grade preview cache under its limit (Settings → Storage); runs quietly in the background."""
    def work():
        try:
            from . import appsettings
            appsettings.prune_previews()
        except Exception:
            pass
    threading.Thread(target=work, daemon=True).start()


# --- Settings, storage, backups, activity --------------------------------------------------------

@app.get("/api/settings")
def settings_get():
    from . import appsettings
    return {**appsettings.load(), "app_name": APP_NAME, "version": __version__, "trial": trial.ON}


class SettingsIn(BaseModel):
    changes: dict


@app.post("/api/settings")
def settings_save(body: SettingsIn):
    from . import appsettings
    s = appsettings.save(body.changes)
    if "cache_limit_gb" in body.changes:
        threading.Thread(target=appsettings.prune_previews, daemon=True).start()
    return s


class ClaudeKeyIn(BaseModel):
    key: str


@app.get("/api/claude/status")
def claude_status():
    """Is there a Claude API key, and does Anthropic accept it? (The key itself is never sent to the page.)"""
    from . import claude_ai
    if not claude_ai.has_key():
        return {"connected": False}
    try:
        claude_ai.check()
        return {"connected": True, "ok": True, "model": claude_ai.MODEL}
    except (PermissionError, RuntimeError) as e:
        return {"connected": True, "ok": False, "error": str(e)}


@app.post("/api/claude/key")
def claude_key(body: ClaudeKeyIn):
    from . import claude_ai
    try:
        claude_ai.save_key(body.key)
    except (ValueError, PermissionError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/claude/forget")
def claude_forget():
    from . import claude_ai
    claude_ai.forget()
    return {"ok": True}


@app.get("/api/settings/storage")
def settings_storage():
    from . import appsettings
    return appsettings.storage()


class CleanIn(BaseModel):
    what: str


@app.post("/api/settings/clean")
def settings_clean(body: CleanIn):
    """Trim the app's own caches (they rebuild themselves) or its old safety copies."""
    from . import appsettings
    fn = {"previews": appsettings.prune_previews, "views": appsettings.clear_views,
          "old_backups": appsettings.remove_old_backups}.get(body.what)
    if not fn:
        raise HTTPException(400, "unknown")
    return {"freed": fn(), "storage": appsettings.storage()}


@app.get("/api/settings/drives")
def settings_drives():
    """Plugged-in drives you could back up to, with free space."""
    from .library import drives
    c = _lib().con()
    out = []
    for did, mount in drives.online_mounts(c).items():
        name = c.execute("SELECT name FROM drives WHERE id=?", (did,)).fetchone()[0]
        try:
            free = shutil.disk_usage(mount).free
        except OSError:
            free = None
        out.append({"id": did, "name": name, "mount": mount, "free": free})
    return out


class BackupIn(BaseModel):
    drive_id: int


@app.post("/api/settings/backup")
def settings_backup(body: BackupIn):
    """Back up your work (not your photos) to a folder on the chosen drive."""
    from . import appsettings
    from .library import drives
    c = _lib().con()
    mount = drives.online_mounts(c).get(body.drive_id)
    if not mount:
        raise HTTPException(409, "That drive isn't plugged in.")
    try:
        return appsettings.backup(c, mount)
    except OSError as e:
        raise HTTPException(500, f"Couldn't write the backup: {e}")


@app.get("/api/activity")
def activity():
    """Everything running in the background (scan, exports, book PDFs, uploads), for the header."""
    import time as _t
    out = []
    lib = _lib()
    if lib.job.get("running"):
        out.append({"id": "scan", "kind": "scan", "label": "Scanning for new photos", "done": lib.job.get("done", 0),
                    "total": lib.job.get("todo", 0), "current": lib.job.get("phase", ""), "finished": False, "cancel": True})
    from .library import importer
    ij = importer.job
    if ij.get("running") or (ij.get("finished_at") and _t.time() - ij["finished_at"] < 90):
        out.append({"id": "import", "kind": "import", "label": "Importing from the card", "done": ij.get("done", 0),
                    "total": ij.get("todo", 0), "current": ij.get("current", ""), "finished": not ij.get("running"),
                    "error": "; ".join(ij.get("errors") or []) or None, "cancel": False})
    now = _t.time()
    for jid, j in list(jobs.items()):
        if "kind" not in j:
            continue
        if j.get("finished") and now - j.setdefault("_ended", now) > 90:
            continue
        out.append({"id": jid, "kind": j["kind"], "label": j.get("label", ""), "done": j.get("done", 0),
                    "total": j.get("total", 0), "current": j.get("current", ""), "waiting": j.get("waiting", []),
                    "error": j.get("error"), "finished": bool(j.get("finished")), "cancel": "cancel" in j})
    return out


# --- Publish to WordPress -----------------------------------------------------------------------

@app.get("/api/publish/settings")
def publish_settings():
    from . import publish
    st = publish.load_settings()
    return {"site": st.get("site", ""), "user": st.get("user", ""), "has_password": bool(publish.get_password(st))}


class PublishSettingsIn(BaseModel):
    site: str
    user: str
    password: str | None = None


@app.post("/api/publish/settings")
def publish_save(body: PublishSettingsIn):
    """Save the website + username (and the application password into the Keychain), then test."""
    from . import publish
    try:
        st = publish.save_settings(body.site, body.user, body.password)
        return {"site": st["site"], "user": st["user"], **publish.test_connection(st)}
    except (ValueError, RuntimeError, publish.WPError) as e:
        n = len("".join((body.password or "").split()))
        hint = (f" What you pasted has {n} characters; a WordPress application password has 24. It isn't your normal "
                "login password: create one with the button below.") if n and n != 24 else ""
        raise HTTPException(400, str(e) + hint)


@app.post("/api/publish/test")
def publish_test():
    from . import publish
    try:
        return publish.test_connection()
    except publish.WPError as e:
        raise HTTPException(400, str(e))


PUBLISH_DEFAULTS = {"title": "", "category": None, "intro": "", "closing": "", "cover": None, "captions": True,
                    "gallery": "carousel", "alt": {},
                    "size": 2048, "strip_gps": True, "post_id": None, "link": None, "uploaded": None}


@app.get("/api/essays/{eid}/publish")
def essay_publish_get(eid: int):
    """This essay's post details for WordPress (saved with the essay)."""
    e = _essay_row(eid)
    src = json.loads(e["source"] or "{}")
    pub = {**PUBLISH_DEFAULTS, "title": e["name"], **(src.get("publish") or {})}
    return pub


class PublishDetailsIn(BaseModel):
    details: dict


@app.post("/api/essays/{eid}/publish")
def essay_publish_save(eid: int, body: PublishDetailsIn):
    c = _lib().con()
    e = _essay_row(eid)
    src = json.loads(e["source"] or "{}")
    keep = {k: v for k, v in body.details.items() if k in PUBLISH_DEFAULTS and k not in ("post_id", "link", "uploaded")}
    src["publish"] = {**PUBLISH_DEFAULTS, **(src.get("publish") or {}), **keep}
    c.execute("UPDATE essays SET source=?, updated_at=datetime('now') WHERE id=?", (json.dumps(src), eid))
    c.commit()
    return src["publish"]


@app.get("/api/essays/{eid}/preview")
def essay_publish_preview(eid: int):
    """A local preview of the post as your website's theme (Andrew Chew Folio) shows a story:
    section, big title, date + frames, all the text, then the photos in rows of 1, 2, 2, 1, 3
    captioned "01 / 12" and the date taken; and its card on the section page. Uses the theme's
    own stylesheet from your site, so it follows later tweaks to the design."""
    import html as H
    from datetime import datetime
    from fastapi.responses import HTMLResponse
    from . import publish
    c, es = _lib().con(), _essay()
    e = _essay_row(eid)
    pub = essay_publish_get(eid)
    its = es.items(c, eid)
    site = (publish.load_settings().get("site") or "https://andrewchewcc.com").rstrip("/")
    cats = {}
    try:
        cats = {x["id"]: x["name"] for x in publish.test_connection()["categories"]}
    except Exception:
        pass
    ids = [it["photo_id"] for it in its]
    times = {r[0]: r[1] for r in c.execute(
        f"SELECT id, capture_time FROM photos WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", ids)}
    feats = es.ensure_features(c, ids)

    def ratio(pid):                     # width / height, from the essay thumbnail (graded version + crop)
        t = (feats.get(pid) or {}).get("thumb")
        try:
            with Image.open(es.ESSAY_THUMBS / t) as im:
                return im.width / im.height
        except Exception:
            return 1.5

    title = H.escape(pub["title"] or e["name"])
    cat = H.escape(cats.get(pub.get("category"), "Stories"))
    n = len(its)
    paras = [x.strip() for t in (pub["intro"], pub["closing"]) for x in (t or "").split("\n\n") if x.strip()]
    lede = "".join(f"<p>{H.escape(x)}</p>" for x in paras) or '<p class="ac-muted"><i>(No write-up yet.)</i></p>'
    date = publish.story_date([times.get(i) for i in ids])
    rows, k = [], 0
    for size in publish.story_rows(n):
        figs, rs = [], []
        for it in its[k:k + size]:
            k += 1
            pid, r = it["photo_id"], ratio(it["photo_id"])
            rs.append(r)
            t = times.get(pid)
            d = datetime.fromisoformat(t[:19]) if t else None         # as the theme: "caption · 1 Dec 2026"
            cap = " · ".join(x for x in (it["title"], f"{d.day} {d:%b %Y}" if d else "") if x)
            figs.append(f'<figure class="ac-fig" style="flex:{r:.4f} 1 0%"><img src="/api/essays/{eid}/slide/{pid}" alt="{H.escape(it["title"] or "")}" loading="lazy">'
                        f'<figcaption class="ac-mono"><span>{k:02d} / {n:02d}</span><span>{H.escape(cap)}</span></figcaption></figure>')
        portrait = " is-portrait" if rs and all(r < 1 for r in rs) else ""
        rows.append(f'<div class="ac-row{portrait}">{"".join(figs)}</div>')
    cover = pub.get("cover") or (ids[0] if ids else None)
    page = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Preview · {title}</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@62..125,400..900&family=Inter:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap">
<link rel="stylesheet" href="{H.escape(site)}/wp-content/themes/andrewchew-folio/style.css">
<style>.pv-bar{{background:#FF6A3D;color:#0F0E0D;font:500 13px Inter,sans-serif;padding:8px 16px;text-align:center}}
.pv-note{{border-top:1px solid #3A3632;padding-top:28px}} .pv-grid{{max-width:420px}}</style></head>
<body class="ac-dark">
<div class="pv-bar"><b>Preview</b> — how this story should look on your website. Nothing has been uploaded.</div>
<header class="ac-head"><nav class="ac-nav"><a class="ac-brand" href="#">Andrew Chew</a>
<div class="ac-links">{"".join(f'<a href="#">{x}</a>' for x in ("Home", "Stories", "Single frames", "Archive", "Lab", "About"))}<a class="ac-pill" href="#">Get in touch</a></div></nav></header>
<main id="main"><article>
<header class="ac-section ac-story-head"><div class="ac-wrap ac-stack">
<p class="ac-mono ac-muted ac-crumbs"><a href="#">{cat}</a></p>
<h1 class="ac-display ac-story-title">{title}</h1>
<div class="ac-story-intro"><dl class="ac-facts">{f'<dt class="ac-mono">Date</dt><dd>{H.escape(date)}</dd>' if date else ""}<dt class="ac-mono">Frames</dt><dd>{n}</dd></dl>
<div class="ac-lede ac-prose">{lede}</div></div></div></header>
<div class="ac-section ac-no-top"><div class="ac-wrap ac-frames">{"".join(rows)}</div></div>
</article>
<section class="ac-section ac-tight-top"><div class="ac-wrap ac-stack pv-note">
<p class="ac-mono ac-muted">How it appears on the {cat} page</p>
<div class="ac-grid pv-grid"><a class="ac-card" href="#"><img src="{f"/api/essays/thumb/{cover}" if cover else ""}" alt="">
<span class="ac-card-text"><span class="ac-card-title">{title}</span><span class="ac-mono">{H.escape(date)}{" · " if date else ""}{n} frames</span></span></a></div>
</div></section></main>
<footer class="ac-foot"><div class="ac-wrap ac-foot-in"><span>&copy; {datetime.now().year} Andrew Chew · Singapore</span></div></footer>
</body></html>"""
    return HTMLResponse(page)


@app.post("/api/essays/{eid}/upload")
def essay_upload(eid: int):
    """Upload as draft: web-size photos to the Media Library + a DRAFT post (background job).
    Nothing on the site is edited or deleted; you publish the draft in WordPress yourself."""
    from . import publish
    _essay_row(eid)
    job_id = uuid.uuid4().hex[:8]
    job = jobs[job_id] = {"kind": "upload", "label": f"Uploading “{_essay_row(eid)['name']}” to your website",
                          "total": 0, "done": 0, "current": "", "waiting": [], "uploaded": [], "result": None,
                          "error": None, "note": None, "finished": False, "cancel": False}

    def work():
        try:
            con = _lib().con()
            job["result"] = publish.upload_essay(con, eid, job=job, cancelled=lambda: job["cancel"])
            if job["result"]:
                publish.set_ready(con, eid, None)            # sent: from now on its draft decides where it's listed
        except Exception as e:
            job["error"] = str(e)
            if job["uploaded"]:
                job["note"] = (f"{len(job['uploaded'])} photo(s) had already been uploaded to your Media Library; "
                               "no post was created. You can delete them in WordPress → Media, or just try again.")
        job["current"] = ""
        job["finished"] = True

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


@app.get("/api/publish/single/{pid}")
def publish_single_info(pid: int):
    """What the Single frame box shows: the photo, and the live page it would join."""
    from . import publish
    try:
        it = publish.single_item(_lib().con(), pid)
        page = publish.single_page()
    except publish.WPError as e:
        raise HTTPException(400, str(e))
    return {"photo": {**{k: it[k] for k in ("photo_id", "stem", "kind", "stale", "online", "drive", "newer", "look", "size",
                                            "small", "date")},
                      "file": Path(it["src"]).name if it["src"] else None, "upload_name": publish.unique_name(it["name"], page["raw"]) + ".jpg"},
            "page": {"title": page["title"], "link": page["link"], "count": page["count"]},
            "already": publish.on_page(page["raw"], it["stem"])}


@app.get("/api/publish/single/{pid}/preview")
def publish_single_preview(pid: int):
    """The picture that would be sent (your latest grade), small."""
    from . import publish
    try:
        it = publish.single_item(_lib().con(), pid)
    except publish.WPError as e:
        raise HTTPException(400, str(e))
    if not it["online"]:
        return essay_thumb(pid)
    return Response(engine.jpeg_bytes(publish.single_image(it, 1000), 85), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class SingleIn(BaseModel):
    photo_id: int
    caption: str = ""
    alt: str = ""
    position: str = "end"
    size: int = 2048
    strip_gps: bool = True


@app.post("/api/publish/single")
def publish_single(body: SingleIn):
    """Add one photo to the live Single frames page (background job). The page's other content stays as it is."""
    from . import publish
    if body.position not in ("start", "end") or body.size not in (1600, 2048, 2560):
        raise HTTPException(400, "Unknown position or size.")
    if any(j.get("kind") == "single" and not j["finished"] for j in jobs.values()):
        raise HTTPException(409, "Another photo is still being added. Wait for it to finish.")
    job_id = uuid.uuid4().hex[:8]
    job = jobs[job_id] = {"kind": "single", "label": "Adding a photo to Single frames", "total": 4, "done": 0,
                          "current": "", "uploaded": [], "result": None, "error": None, "note": None,
                          "finished": False, "cancel": False, "changed": False}

    def work():
        try:
            con = _lib().con()
            job["result"] = publish.upload_single(con, body.photo_id, body.caption, body.alt, body.position,
                                                  body.size, body.strip_gps, job=job, cancelled=lambda: job["cancel"])
            if job["result"]:
                publish.frame_live(con, body.photo_id, body.caption, job["result"]["link"], job["result"]["media_id"])
        except Exception as e:
            job["error"] = str(e)
            if job["changed"]:
                job["note"] = "The page may have been changed: open it to check before trying again."
            elif job["uploaded"]:
                job["note"] = ("The photo is in your Media Library, but wasn't confirmed as added to the page. Look at the page "
                               "before trying again, so it isn't added twice.")
        job["current"] = ""
        job["finished"] = True

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


class PublishPhotosIn(BaseModel):
    name: str
    photo_ids: list[int] = []
    view: dict | None = None
    look: str = "leica-m9"


@app.post("/api/publish/from_photos")
def publish_from_photos(body: PublishPhotosIn):
    """Library → Publish…: an essay with all these photos, in shooting order, ready to publish."""
    c, es = _lib().con(), _essay()
    ids = body.photo_ids or (_view_ids(c, body.view) if body.view else [])
    if not ids:
        raise HTTPException(400, "Select some photos first.")
    times = {r[0]: r[1] or "" for r in c.execute(
        f"SELECT id, capture_time FROM photos WHERE id IN ({','.join('?' * len(ids))})", ids)}
    ids = sorted(dict.fromkeys(ids), key=lambda i: times.get(i, ""))
    try:
        eid, _ = es.create_from_brief(c, body.name.strip() or "Untitled", ids, {"count": len(ids)}, body.look,
                                      origin={"type": "library-publish"})
    except ValueError as e:
        raise HTTPException(400, str(e))
    es.set_order(c, eid, ids)                  # shooting order, as in the shoot
    from . import publish
    publish.set_ready(c, eid, True)
    return {"id": eid, "count": len(ids)}


# The Publish tab: what is waiting. Only a list in this library; nothing here talks to the website except /live, which reads.

@app.get("/api/publish/queue")
def publish_queue():
    from . import publish
    return publish.queue(_lib().con())


class ReadyIn(BaseModel):
    on: bool = True


@app.post("/api/publish/queue/{eid}")
def publish_ready(eid: int, body: ReadyIn):
    """Put an essay in Publish, or take it off the list (its draft on the website, if any, stays)."""
    from . import publish
    _essay_row(eid)
    publish.set_ready(_lib().con(), eid, body.on)
    return {"ok": True}


class FramesIn(BaseModel):
    photo_ids: list[int]
    captions: dict[int, str] = {}


@app.post("/api/publish/frames")
def publish_frames_add(body: FramesIn):
    from . import publish
    return {"added": publish.add_frames(_lib().con(), body.photo_ids, body.captions)}


class FrameIn(BaseModel):
    caption: str | None = None
    alt: str | None = None
    position: str | None = None
    strip_gps: bool | None = None


@app.post("/api/publish/frames/{pid}")
def publish_frame_save(pid: int, body: FrameIn):
    from . import publish
    if body.position not in (None, "start", "end"):
        raise HTTPException(400, "Unknown position.")
    publish.save_frame(_lib().con(), pid, **body.model_dump(exclude_none=True))
    return {"ok": True}


@app.delete("/api/publish/frames/{pid}")
def publish_frame_remove(pid: int):
    """Off the list. A photo already on the website stays there."""
    from . import publish
    publish.remove_frame(_lib().con(), pid)
    return {"ok": True}


@app.get("/api/publish/live")
def publish_live():
    """What is really on the website now (reading only): the posts made from essays here, and the single frames."""
    from . import publish
    try:
        return {"essays": publish.post_states(_lib().con()), "frames": publish.frames_on_page(_lib().con())}
    except publish.WPError as e:
        raise HTTPException(400, str(e))


@app.post("/api/publish/forget")
def publish_forget():
    from . import publish
    publish.forget()
    return {"ok": True}


# --- Second look: overlooked photos ------------------------------------------------------

@app.get("/api/library/second")
def library_second(mode: str = "second", year: str = "", date_from: str = "", date_to: str = "",
                   folder_id: int = 0, offset: int = 0, limit: int = 120):
    """The Library's Second look views: "second" (worth a second look) or "this_day", for one
    shoot, a year, dates or everything. Results are Library photos plus the reasons."""
    from .library import search, secondlook
    c = _lib().con()
    scoped = folder_id or year or date_from or date_to
    view = "this_day" if mode == "this_day" else ("period" if scoped else "gems")
    res = secondlook.suggestions(c, view, categories=None, year=year or None, date_from=date_from or None,
                                 date_to=date_to or None, folder_id=folder_id or None, offset=offset,
                                 limit=min(limit, 300), undecided=True)
    out = []
    for r in res["results"]:
        ph = search.photo(c, r["id"])
        if ph:
            out.append({**ph, "reasons": r["reasons"]})
    return {"total": res["total"], "results": out, "note": res["note"]}


@app.get("/api/library/recent")
def library_recent(days: int = 7, offset: int = 0, limit: int = 200):
    """Recent work: photos graded, cropped or exported in the last `days` days, newest first."""
    from .library import recent
    return recent.recent(_lib().con(), days=max(1, min(days, 366)), offset=offset, limit=min(limit, 500))


class DecideIn(BaseModel):
    decision: str | None = None


@app.post("/api/second/decide/{photo_id}")
def second_decide(photo_id: int, body: DecideIn):
    from .library import secondlook
    try:
        secondlook.decide(_lib().con(), photo_id, body.decision)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "counts": secondlook.counts(_lib().con())}


# --- Cull ----------------------------------------------------------------------------------

def _cull():
    from .library import cull
    return cull


def _photo_file(photo_id):
    """(path or None if drive offline, kind, row) for a library photo."""
    from .library import drives
    c = _lib().con()
    r = c.execute("""SELECT f.drive_id, f.rel_path, f.kind, f.missing FROM photos p JOIN files f ON f.id = p.primary_file_id
                     WHERE p.id = ?""", (photo_id,)).fetchone()
    if not r:
        raise HTTPException(404, "unknown photo")
    mount = drives.online_mounts(c).get(r["drive_id"])
    return (Path(mount) / r["rel_path"] if mount and not r["missing"] else None), r["kind"], r


def _focus_point(feat):
    """Where to zoom by default: the eyes of the best face, else the main subject's centre."""
    if feat.get("face_box"):
        b = feat["face_box"]
        return [round(b[0] + b[2] / 2, 4), round(b[1] + b[3] * 0.38, 4)]
    if feat.get("subject_box"):
        b = feat["subject_box"]
        return [round(b[0] + b[2] / 2, 4), round(b[1] + b[3] / 2, 4)]
    return [0.5, 0.5]


@app.get("/api/cull/state")
def cull_state():
    c = _lib().con()
    cull = _cull()
    sessions = []
    # newest activity first (a cull you resumed and finished today comes first, however old it is)
    for r in c.execute("""SELECT s.id, s.label, s.scope, s.created_at, s.finished_at,
                                 MAX(COALESCE((SELECT MAX(at) FROM cull_log l WHERE l.session_id = s.id), ''),
                                     COALESCE(s.finished_at, ''), s.created_at) AS last
                          FROM cull_sessions s ORDER BY last DESC, s.id DESC LIMIT 12"""):
        g = c.execute("SELECT COUNT(*), COALESCE(SUM(done), 0) FROM cull_groups WHERE session_id=?", (r["id"],)).fetchone()
        rate, n = cull.session_agreement(c, r["id"])
        sc = json.loads(r["scope"] or "{}")
        sessions.append({"id": r["id"], "shoots": sc.get("folder_ids") or ([sc["folder_id"]] if sc.get("folder_id") else []),
                         "label": r["label"], "created": r["created_at"], "finished": r["finished_at"], "last": r["last"],
                         "groups": g[0], "done": g[1], "agreement": rate, "agreement_groups": n})
    shoots = [{"id": r[0], "name": PurePath(r[1]).name, "photos": r[2]} for r in c.execute(
        """SELECT fo.id, fo.rel_path, COUNT(p.id) FROM folders fo JOIN photos p ON p.folder_id = fo.id
           GROUP BY fo.id ORDER BY fo.rel_path DESC""")]
    new = len(cull.scope_photo_ids(c, {"new": True}))
    return {"sessions": sessions, "shoots": shoots, "new_since_last": new, "learning": cull.learning_info(c)}


@app.get("/api/cull/open")
def cull_open():
    """For the Library's side: part-way culls that aren't one shoot's (a date range, new photos), and how many
    photos are new since the last cull."""
    c, cull = _lib().con(), _cull()
    out = []
    for r in c.execute("SELECT id, label, scope FROM cull_sessions WHERE finished_at IS NULL ORDER BY id DESC"):
        if cull._is_shoot_cull(json.loads(r["scope"] or "{}")):
            continue
        g = c.execute("SELECT COUNT(*), COALESCE(SUM(done), 0) FROM cull_groups WHERE session_id=?", (r["id"],)).fetchone()
        out.append({"id": r["id"], "label": r["label"], "groups": g[0], "done": g[1]})
    return {"open": out, "new": len(cull.scope_photo_ids(c, {"new": True, "categories": []}))}


@app.get("/api/cull/for_shoot/{folder_id}")
def cull_for_shoot(folder_id: int):
    """This shoot's cull, if there is one: to resume or review it straight from the Library."""
    c = _lib().con()
    sid = _cull().shoot_session(c, folder_id)
    if not sid:
        return {"session": None}
    s = c.execute("SELECT finished_at FROM cull_sessions WHERE id=?", (sid,)).fetchone()
    g = c.execute("SELECT COUNT(*), COALESCE(SUM(done), 0) FROM cull_groups WHERE session_id=?", (sid,)).fetchone()
    return {"session": sid, "finished": s["finished_at"], "groups": g[0], "done": g[1]}


@app.get("/api/cull/second/{sid}")
def cull_second(sid: int):
    """After a cull: frames you didn't decide on that deserve another look, plus high-scoring rejects."""
    c = _lib().con()
    out = _cull().second_look(c, sid)
    names = {r[0]: PurePath(r[1]).name for r in c.execute(
        f"""SELECT p.id, f.rel_path FROM photos p JOIN files f ON f.id = p.primary_file_id
            WHERE p.id IN ({','.join('?' * len(out['unmarked'] + out['rejects'])) or 'NULL'})""",
        [x["id"] for x in out["unmarked"] + out["rejects"]])}
    for x in out["unmarked"] + out["rejects"]:
        x["name"] = names.get(x["id"], "")
    return out


class CullStartIn(BaseModel):
    scope: dict
    label: str = ""


@app.post("/api/cull/start")
def cull_start(body: CullStartIn):
    c, cull = _lib().con(), _cull()
    sc = body.scope or {}
    with _cull_start_lock:                 # two quick clicks used to make two copies of the same cull
        if sc.get("folder_id") and not sc.get("date_from") and not sc.get("date_to") and not sc.get("new"):
            sid = cull.shoot_session(c, sc["folder_id"])
            if sid and c.execute("SELECT finished_at FROM cull_sessions WHERE id=?", (sid,)).fetchone()[0] is None:
                return {"session": sid}    # this shoot's unfinished cull: carry on with it
        try:
            sid = cull.start_session(c, body.scope, body.label or "Cull")
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {"session": sid}


_cull_start_lock = threading.Lock()


@app.get("/api/cull/session/{sid}")
def cull_session(sid: int):
    from .library import drives
    c = _lib().con()
    s = c.execute("SELECT * FROM cull_sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        raise HTTPException(404, "unknown cull")
    groups = [{"idx": r["idx"], "ids": json.loads(r["photo_ids"]), "suggested": r["suggested"],
               "order": json.loads(r["order_ids"] or "[]"), "unsure": bool(r["unsure"]),
               "reasons": json.loads(r["reasons"] or "[]"), "done": bool(r["done"])}
              for r in c.execute("SELECT * FROM cull_groups WHERE session_id=? ORDER BY idx", (sid,))]
    ids = [i for g in groups for i in g["ids"]]
    mounts = drives.online_mounts(c)
    frames = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        qs = ",".join("?" * len(chunk))
        for r in c.execute(f"""SELECT p.id, p.capture_time, p.rating AS on1, f.rel_path, f.drive_id, f.missing,
                                      m.flag, m.rating, sc.features
                               FROM photos p JOIN files f ON f.id = p.primary_file_id
                               LEFT JOIN marks m ON m.photo_id = p.id LEFT JOIN scene sc ON sc.photo_id = p.id
                               WHERE p.id IN ({qs})""", chunk):
            feat = json.loads(r["features"]) if r["features"] else {}
            frames[r["id"]] = {"id": r["id"], "time": r["capture_time"], "name": PurePath(r["rel_path"]).name,
                               "folder": PurePath(r["rel_path"]).parent.name, "on1": r["on1"],
                               "online": r["drive_id"] in mounts and not r["missing"], "flag": r["flag"],
                               "rating": r["rating"], "focus": _focus_point(feat)}
    # Photos can leave the library after a cull started (merged into their RAW, or deleted and
    # removed): leave them out, and drop groups that end up empty.
    for g in groups:
        g["ids"] = [i for i in g["ids"] if i in frames]
        g["order"] = [i for i in g["order"] if i in frames]
        if g["suggested"] not in frames:
            g["suggested"] = (g["order"] or g["ids"] or [None])[0]
    groups = [g for g in groups if g["ids"]]
    first_open = next((k for k, g in enumerate(groups) if not g["done"]), 0)
    _warm_views([i for g in groups[first_open:] + groups[:first_open] for i in g["ids"]])
    return {"id": sid, "label": s["label"], "scope": json.loads(s["scope"] or "{}"), "finished": s["finished_at"], "groups": groups, "frames": frames}


class MarkIn(BaseModel):
    session: int
    photo_id: int
    action: str
    value: int | None = None


@app.post("/api/cull/mark")
def cull_mark(body: MarkIn):
    try:
        _cull().mark(_lib().con(), body.session, body.photo_id, body.action, body.value)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class DoneIn(BaseModel):
    session: int
    idx: int
    done: bool = True


@app.post("/api/cull/done")
def cull_done(body: DoneIn):
    c = _lib().con()
    c.execute("UPDATE cull_groups SET done=? WHERE session_id=? AND idx=?", (int(body.done), body.session, body.idx))
    c.commit()
    return {"ok": True}


class FinishIn(BaseModel):
    session: int


@app.delete("/api/cull/session/{sid}")
def cull_delete(sid: int):
    _cull().delete_session(_lib().con(), sid)
    return cull_state()


class SendIn(BaseModel):
    session: int


@app.post("/api/cull/send")
def cull_send(body: SendIn):
    """Open this cull's picks in Grade, in culling order (across folders)."""
    c = _lib().con()
    s = c.execute("SELECT label FROM cull_sessions WHERE id=?", (body.session,)).fetchone()
    ids = _cull().session_picks(c, body.session)
    if not ids:
        raise HTTPException(400, "No picks in this cull yet — press P on the frames you want.")
    return _open_in_grade(ids, f"Picks · {s['label'] if s else 'cull'}")


def _open_in_grade(ids, label):
    """Open these library photos in Grade as a collection, in the order given."""
    paths, offline = [], 0
    for pid in ids:
        path, _, _ = _photo_file(pid)
        if path is None:
            offline += 1
        elif raw.is_raw(path) or raw.is_jpeg(path):
            paths.append(path)
    if not paths:
        raise HTTPException(409, "These photos' drive is offline — plug it in to grade them.")
    state["collection"] = {"label": label, "paths": paths}
    return {**get_state(), "offline": offline}


class LibGradeIn(BaseModel):
    photo_ids: list[int]
    label: str = "Selected"


@app.post("/api/library/grade")
def library_grade(body: LibGradeIn):
    """Library → Grade: the picks of a shoot, or the photos you selected."""
    if not body.photo_ids:
        raise HTTPException(400, "Select some photos first.")
    return _open_in_grade(body.photo_ids, body.label)


@app.post("/api/cull/finish")
def cull_finish(body: FinishIn):
    c = _lib().con()
    c.execute("UPDATE cull_sessions SET finished_at=datetime('now') WHERE id=?", (body.session,))
    c.commit()
    rate, n = _cull().session_agreement(c, body.session)
    try:
        learned = _cull().retrain(c)           # learn from this cull for the next ones
    except Exception:
        learned = None
    ids = [i for r in c.execute("SELECT photo_ids FROM cull_groups WHERE session_id=?", (body.session,))
           for i in json.loads(r[0])]
    qs = ",".join("?" * len(ids)) or "NULL"
    counts = dict(c.execute(f"SELECT flag, COUNT(*) FROM marks WHERE photo_id IN ({qs}) AND flag IS NOT NULL GROUP BY flag", ids).fetchall())
    return {"agreement": rate, "agreement_groups": n, "picks": counts.get("pick", 0), "rejects": counts.get("reject", 0),
            "learned": learned}


VIEW_EDGE = 1400


LARGE_EDGE = 2600                          # one frame filling the window (Cull, the large photo page)


def _view_file(photo_id, large=False):
    """Disk cache (internal disk) for large cull views; named after the source file version."""
    from .library import LIBRARY_DIR
    r = _lib().con().execute("""SELECT f.quick_hash FROM photos p JOIN files f ON f.id = p.primary_file_id
                                WHERE p.id = ?""", (photo_id,)).fetchone()
    d = LIBRARY_DIR / "views"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{photo_id}_{(r[0] if r else 'x')[:8]}{'_l' if large else ''}.jpg"


def _make_view(photo_id, large=False):
    from .library import scene
    dst = _view_file(photo_id, large)
    if dst.exists():
        return dst
    path, kind, _ = _photo_file(photo_id)
    if path is None:
        return None
    im = scene.upright_preview(path, kind)
    edge = LARGE_EDGE if large else VIEW_EDGE
    im.thumbnail((edge, edge), Image.LANCZOS)
    tmp = dst.with_name(f"{dst.stem}.{uuid.uuid4().hex[:6]}.tmp")   # unique: the background warm-up
    tmp.write_bytes(engine.jpeg_bytes(im, 85))                       # may be making the same view
    tmp.replace(dst)
    return dst


def _warm_views(ids):
    """Prepare every frame's large view in the background, in culling order."""
    from concurrent.futures import ThreadPoolExecutor

    def one(i):
        try:
            _make_view(i)
        except Exception:
            pass

    def go():
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(one, ids))
    threading.Thread(target=go, daemon=True).start()


@app.get("/api/cull/view/{photo_id}")
def cull_view(photo_id: int, large: int = 0):
    """A large view of the frame from the camera's preview (thumbnail if the drive is offline).
    large=1: sharper, for one frame that fills the window."""
    dst = _view_file(photo_id, bool(large))
    if not dst.exists():
        dst = _make_view(photo_id, bool(large))
    if dst is None:
        return library_thumb(photo_id)
    return FileResponse(dst, media_type="image/jpeg", headers=_RECHECK)


_full_lock = threading.Lock()


@app.get("/api/cull/full/{photo_id}")
def cull_full(photo_id: int, raw_decode: int = 0):
    """The whole frame at full size, for panning around at 100%. From the camera preview, or
    (raw_decode=1, when the preview is smaller than the sensor, e.g. Fuji) from the RAW with a
    quick demosaic. Cached on the internal disk (only the last few)."""
    from .library import scene
    path, kind, _ = _photo_file(photo_id)
    if path is None:
        raise HTTPException(409, "Drive offline — plug it in to zoom to 100%.")
    d = _view_file(photo_id).parent / "full"
    d.mkdir(exist_ok=True)
    dst = d / f"{_view_file(photo_id).stem}{'_raw' if raw_decode else ''}.jpg"
    fw, fh = raw.full_size(path)
    with _full_lock:                       # one big decode at a time
        if not dst.exists():
            if raw_decode and kind == "raw":
                rgb16 = raw.decode(path, fast=True)
                _, gain = engine.preview_linear(path)
                h = rgb16.shape[0]
                parts = [engine.to_image(pipeline.base(raw.to_float(rgb16[y:y + 512]), gain)) for y in range(0, h, 512)]
                im = Image.new("RGB", (rgb16.shape[1], h))
                for k, part in enumerate(parts):
                    im.paste(part, (0, k * 512))
            else:
                im = scene.upright_preview(path, kind, full=True)
            tmp = dst.with_name(f"{dst.stem}.{uuid.uuid4().hex[:6]}.tmp")
            im.save(tmp, "JPEG", quality=88)
            tmp.replace(dst)
            for old in sorted(d.glob("*.jpg"), key=lambda q: q.stat().st_mtime)[:-8]:
                old.unlink()               # keep the cache small
    with Image.open(dst) as im:
        w = im.width
    pct = round(100 * w / fw)
    can_raw = kind == "raw" and not raw_decode and pct < 95
    return FileResponse(dst, media_type="image/jpeg",
                        headers={"X-Zoom": "100% (RAW)" if raw_decode else (f"{pct}% (camera preview)" if pct < 95 else "100%"),
                                 "X-Can-Full": "1" if can_raw else "0", "Cache-Control": "no-store"})


@app.get("/api/cull/zoom/{photo_id}")
def cull_zoom(photo_id: int, w: int = 1200, h: int = 800, full: int = 0):
    """100% crop centred on the face (or main subject). `full=1` decodes the RAW itself when the
    camera preview is smaller than the sensor (e.g. Fuji), for a true 100%."""
    from .library import scene
    path, kind, _ = _photo_file(photo_id)
    if path is None:
        raise HTTPException(409, "Drive offline — plug it in to zoom to 100%.")
    feat = _lib().con().execute("SELECT features FROM scene WHERE photo_id=?", (photo_id,)).fetchone()
    f = json.loads(feat[0]) if feat else {}
    box = f.get("face_box") or f.get("subject_box") or [0.4, 0.4, 0.2, 0.2]
    fw, fh = raw.full_size(path)
    eye_line = 0.38 if f.get("face_box") else 0.5          # faces: centre on the eyes

    def window(W, H):
        cx, cy = (box[0] + box[2] / 2) * W, (box[1] + box[3] * eye_line) * H
        x0 = int(max(0, min(W - w, cx - w / 2)))
        y0 = int(max(0, min(H - h, cy - h / 2)))
        return x0, y0, min(W, x0 + w), min(H, y0 + h)

    if full and kind == "raw":
        rgb16 = raw.decode(path, fast=True)                # full-res, lens-corrected, upright
        x0, y0, x1, y1 = window(rgb16.shape[1], rgb16.shape[0])
        _, gain = engine.preview_linear(path)              # tone only the visible crop
        crop = engine.to_image(pipeline.base(raw.to_float(rgb16[y0:y1, x0:x1]), gain))
        note = "100% (RAW)"
    else:
        im = scene.upright_preview(path, kind, full=True)
        pct = round(100 * im.width / fw)
        note = f"{pct}% (camera preview)" if pct < 95 else "100%"
        crop = im.crop(window(im.width, im.height))
    return Response(engine.jpeg_bytes(crop, 90), media_type="image/jpeg",
                    headers={"X-Zoom": note, "X-Can-Full": "1" if (kind == "raw" and not full and im.width < fw * 0.95) else "0",
                             "Cache-Control": "no-store"})


# --- Essays ---------------------------------------------------------------------------------

def _essay():
    from .library import essay
    return essay


def _essay_row(eid):
    r = _lib().con().execute("SELECT * FROM essays WHERE id=?", (eid,)).fetchone()
    if not r:
        raise HTTPException(404, "unknown essay")
    return r


@app.get("/api/essays")
def essays_list():
    c = _lib().con()
    rows = c.execute("""SELECT e.id, e.name, e.target, e.updated_at, COUNT(i.photo_id) AS n,
                        (SELECT photo_id FROM essay_items WHERE essay_id = e.id ORDER BY pos LIMIT 1) AS cover
                        FROM essays e LEFT JOIN essay_items i ON i.essay_id = e.id GROUP BY e.id ORDER BY e.updated_at DESC""")
    return [{"id": r["id"], "name": r["name"], "target": r["target"], "count": r["n"], "updated": r["updated_at"],
             "cover": r["cover"]} for r in rows]


class EssayNewIn(BaseModel):
    name: str
    source: dict
    target: int = 20
    look: str = "leica-m9"
    brief: dict = {}


@app.post("/api/essays")
def essays_new(body: EssayNewIn):
    """From the Essays tab: gather the source's photos, then choose the best `target` to the brief."""
    c, es = _lib().con(), _essay()
    try:
        ids = es.source_photo_ids(c, body.source)
        if not ids:
            raise ValueError("No photos match — try other words, or another source.")
        eid, note = es.create_from_brief(c, body.name.strip() or "Untitled essay", ids,
                                         {**body.brief, "count": body.target}, body.look, origin=body.source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": eid, "note": note, "pool": len(ids)}


class EssayBriefIn(BaseModel):
    name: str
    photo_ids: list[int] = []
    view: dict | None = None        # the Library's current filters, when nothing is selected
    brief: dict = {}
    look: str = "leica-m9"


def _view_ids(c, v):
    """Every photo in a Library view (not just the page on screen); with search words, the clear matches."""
    from .library import search, tags as tagdb
    text = (v.get("q") or "").strip()
    graded = v.get("graded", "")
    res = search.search(c, text, limit=100000, categories=None, year=v.get("year") or None,
                        date_from=v.get("date_from") or None, date_to=v.get("date_to") or None,
                        camera=v.get("camera") or None,
                        graded=None if graded == "" else graded if graded in ("edited", "stale") else graded == "1",
                        folder_id=int(v["folder_id"]) if v.get("folder_id") else None, flag=v.get("flag") or None,
                        stars=int(v.get("stars") or 0) or None, order="oldest",
                        tags=tagdb.split(v.get("tags") or ""), untagged=bool(v.get("untagged")))
    rows = res["results"]
    return [r["id"] for r in rows if not text or r.get("strong", True)]   # a tag-only search: every tagged photo


@app.post("/api/essays/brief")
def essay_from_brief(body: EssayBriefIn):
    """Library → Make an essay: choose the best N from a selection or view, in a suggested order."""
    c = _lib().con()
    ids = body.photo_ids or (_view_ids(c, body.view) if body.view else [])
    try:
        eid, note = _essay().create_from_brief(c, body.name.strip() or "Untitled essay", ids, body.brief, body.look)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": eid, "note": note, "pool": len(ids)}


@app.post("/api/essays/count")
def essay_pool_count(body: EssayBriefIn):
    """How many photos a view holds (for the brief form)."""
    c = _lib().con()
    return {"count": len(body.photo_ids) if body.photo_ids else len(_view_ids(c, body.view or {}))}


class AiUseIn(BaseModel):
    field: str
    text: str


@app.get("/api/essays/{eid}/ai")
def essay_ai_get(eid: int):
    """The AI editor's last review of this essay (if any) and what a new one would cost."""
    from . import claude_ai
    from .library import essay_ai
    _essay_row(eid)
    c = _lib().con()
    return {"connected": claude_ai.has_key(), "plan": essay_ai.plan(c, eid), "review": essay_ai.saved(c, eid)}


@app.post("/api/essays/{eid}/ai/review")
def essay_ai_review(eid: int):
    """Ask Claude to review the essay (small previews only; takes a minute or two)."""
    from .library import essay_ai
    _essay_row(eid)
    try:
        return essay_ai.review(_lib().con(), eid)
    except (ValueError, PermissionError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/essays/{eid}/ai/alt")
def essay_ai_alt_plan(eid: int):
    from . import claude_ai
    from .library import essay_ai
    _essay_row(eid)
    return {"connected": claude_ai.has_key(), "estimate": essay_ai.alt_plan(_lib().con(), eid)}


@app.post("/api/essays/{eid}/ai/alt")
def essay_ai_alt(eid: int):
    """Claude writes alt text for each photo (saved with the post details; editable in Publish)."""
    from .library import essay_ai
    _essay_row(eid)
    try:
        return essay_ai.write_alt_text(_lib().con(), eid)
    except (ValueError, PermissionError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/essays/{eid}/ai/use")
def essay_ai_use(eid: int, body: AiUseIn):
    from .library import essay_ai
    _essay_row(eid)
    try:
        essay_ai.use_for_post(_lib().con(), eid, body.field, body.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/essays/{eid}")
def essay_get(eid: int):
    from .library import drives
    c, es = _lib().con(), _essay()
    e = _essay_row(eid)
    its = es.items(c, eid)
    ids = [i["photo_id"] for i in its]
    feats = es.ensure_features(c, ids)
    mounts = drives.online_mounts(c)
    info = {r["id"]: r for r in c.execute(f"""SELECT p.id, p.capture_time, f.rel_path, f.drive_id, f.missing FROM photos p
                                             JOIN files f ON f.id = p.primary_file_id
                                             WHERE p.id IN ({','.join('?' * len(ids)) or 'NULL'})""", ids)}
    why = (json.loads(e["source"] or "{}").get("reasons") or {})
    photos = []
    for it in its:
        pid, r = it["photo_id"], info.get(it["photo_id"])
        fv = feats.get(pid, {})
        photos.append({"id": pid, "locked": bool(it["locked"]), "title": it["title"] or "", "paired": bool(it["paired"]),
                       "name": PurePath(r["rel_path"]).stem if r else str(pid), "time": r["capture_time"] if r else None,
                       "image": fv.get("image", "raw"), "online": bool(r and r["drive_id"] in mounts and not r["missing"]),
                       "scale": (fv.get("pace") or {}).get("scale"), "why": why.get(str(pid), [])})
    versions = [{"id": v["id"], "name": v["name"], "created": v["created_at"]}
                for v in c.execute("SELECT id, name, created_at FROM essay_versions WHERE essay_id=? ORDER BY id DESC", (eid,))]
    src = json.loads(e["source"] or "{}")
    brief = src.get("brief") or {"count": e["target"] or len(photos), "theme": "", "colour": "mix", "per_shoot": None}
    return {"id": eid, "name": e["name"], "target": e["target"], "look": e["look"],
            "source": {k: v for k, v in src.items() if k not in ("ids", "reasons", "extra", "piles")}, "brief": brief,
            "piles": src.get("piles") or [], "pool": 0 if src.get("type") == "search" else len(es.essay_pool(c, src)), "photos": photos, "versions": versions}


@app.get("/api/essays/{eid}/table")
def essay_table(eid: int):
    """The light table: the essay and every photo it was chosen from, with what the page needs to guide you
    (shot size, light, colour, strength, how well each photo leads into each other one)."""
    from .library import drives
    c, es = _lib().con(), _essay()
    _essay_row(eid)
    t = es.table(c, eid)
    ids = t["pool"]
    feats = es.ensure_features(c, ids)
    mounts = drives.online_mounts(c)
    rows = {r["id"]: r for r in c.execute(f"""SELECT p.id, f.rel_path, f.drive_id, f.missing FROM photos p
                                             JOIN files f ON f.id = p.primary_file_id
                                             WHERE p.id IN ({','.join('?' * len(ids)) or 'NULL'})""", ids)}
    for pid in ids:
        r = rows.get(pid)
        t["photos"][pid].update({"id": pid, "name": PurePath(r["rel_path"]).stem if r else str(pid),
                                 "image": feats.get(pid, {}).get("image", "raw"),
                                 "online": bool(r and r["drive_id"] in mounts and not r["missing"]),
                                 "why": t["reasons"].get(pid, [])})
    return t


class EssayPatchIn(BaseModel):
    name: str | None = None
    target: int | None = None
    look: str | None = None
    brief: dict | None = None


@app.patch("/api/essays/{eid}")
def essay_patch(eid: int, body: EssayPatchIn):
    c = _lib().con()
    _essay_row(eid)
    for k in ("name", "target", "look"):
        v = getattr(body, k)
        if v is not None:
            c.execute(f"UPDATE essays SET {k}=?, updated_at=datetime('now') WHERE id=?", (v, eid))
    if body.brief is not None:              # e.g. Undo after a re-choose
        src = json.loads(c.execute("SELECT source FROM essays WHERE id=?", (eid,)).fetchone()[0] or "{}")
        src["brief"] = body.brief
        c.execute("UPDATE essays SET source=?, target=? WHERE id=?", (json.dumps(src), body.brief.get("count"), eid))
    c.commit()
    return {"ok": True}


@app.delete("/api/essays/{eid}")
def essay_delete(eid: int):
    _essay().delete(_lib().con(), eid)
    return essays_list()


class OrderIn(BaseModel):
    order: list[int]
    locked: dict[str, bool] = {}
    titles: dict[str, str] = {}
    paired: dict[str, bool] | None = None
    piles: list[dict] | None = None         # how the table is sorted; left alone when missing


@app.post("/api/essays/{eid}/order")
def essay_order(eid: int, body: OrderIn):
    _essay_row(eid)
    c, es = _lib().con(), _essay()
    out = {i["photo_id"] for i in es.items(c, eid)} - set(body.order)
    if body.piles is not None:
        es.set_piles(c, eid, body.piles)
    es.set_order(c, eid, body.order, locked={int(k): v for k, v in body.locked.items()},
                 titles={int(k): v for k, v in body.titles.items()},
                 paired=None if body.paired is None else {int(k): v for k, v in body.paired.items()})
    if out:                                 # taken out of the essay: always back on the table, wherever it came from
        es.put_on_table(c, eid, out, quick=True)
    return {"ok": True}


class AddIn(BaseModel):
    photo_ids: list[int] = []
    source: dict | None = None
    where: str = "essay"                    # "table": to choose from, not in the essay yet


@app.post("/api/essays/{eid}/add")
def essay_add(eid: int, body: AddIn):
    c, es = _lib().con(), _essay()
    _essay_row(eid)
    ids = list(body.photo_ids)
    if body.source:
        try:
            ids += es.source_photo_ids(c, body.source)
        except ValueError as e:
            raise HTTPException(400, str(e))
    if body.where == "table":
        return {"added": es.put_on_table(c, eid, ids)}
    before = len(es.items(c, eid))
    es.add(c, eid, ids)
    src = json.loads(c.execute("SELECT source FROM essays WHERE id=?", (eid,)).fetchone()[0] or "{}")
    if src.get("type") == "photos":         # photos added by hand join the pool (and so the bench)
        src["ids"] = list(dict.fromkeys(list(src.get("ids", [])) + ids))
        c.execute("UPDATE essays SET source=? WHERE id=?", (json.dumps(src), eid))
        c.commit()
    return {"added": len(es.items(c, eid)) - before}


@app.get("/api/essays/{eid}/transitions")
def essay_transitions(eid: int, order: str):
    ids = [int(x) for x in order.split(",") if x]
    return _essay().transitions_for(_lib().con(), ids)


class SuggestIn(BaseModel):
    style: str = "flow"
    arc: str = "day_to_night"


@app.post("/api/essays/{eid}/suggest")
def essay_suggest(eid: int, body: SuggestIn):
    """A suggested order (not applied: the page applies it, so Undo works)."""
    _essay_row(eid)
    if body.style not in ("flow", "time", "mood", "classic", "quiet", "juxtaposition"):
        raise HTTPException(400, "unknown style")
    return _essay().sequence(_lib().con(), eid, body.style, body.arc)


@app.get("/api/essays/{eid}/check")
def essay_check(eid: int, order: str):
    """The photobook guidelines as a checklist for this order (see library/craft.py)."""
    _essay_row(eid)
    return _essay().craft_check(_lib().con(), [int(x) for x in order.split(",") if x])


class FixIn(BaseModel):
    order: list[int]
    kind: str
    positions: list[int] = []
    locked: list[int] = []
    rule: str | None = None


@app.post("/api/essays/{eid}/fix")
def essay_fix(eid: int, body: FixIn):
    """One step towards fixing a checklist item: a new order (not applied: the page applies it, so Undo works)."""
    _essay_row(eid)
    if body.kind not in ("opener", "closer", "move"):
        raise HTTPException(400, "unknown fix")
    return {"order": _essay().craft_fix(_lib().con(), body.order, body.kind, body.positions, body.locked, body.rule)}


@app.get("/api/essays/{eid}/pairs")
def essay_pairs(eid: int, limit: int = 30):
    _essay_row(eid)
    return _essay().pairs(_lib().con(), eid, limit=limit)


class PairMarkIn(BaseModel):
    a: int
    b: int
    verdict: str | None = None
    rhyme: str | None = None


@app.post("/api/pairs/mark")
def pair_mark(body: PairMarkIn):
    try:
        _essay().mark_pair(_lib().con(), body.a, body.b, body.verdict, body.rhyme)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


def _with_names(c, rows):
    ids = [r["id"] for r in rows]
    names = {r[0]: PurePath(r[1]).stem for r in c.execute(
        f"""SELECT p.id, f.rel_path FROM photos p JOIN files f ON f.id = p.primary_file_id
            WHERE p.id IN ({','.join('?' * len(ids)) or 'NULL'})""", ids)}
    return [{**r, "name": names.get(r["id"], "")} for r in rows]


@app.get("/api/essays/{eid}/bench")
def essay_bench(eid: int, limit: int = 60):
    """Photos from the essay's pool that aren't in it, best first, with why not."""
    _essay_row(eid)
    c = _lib().con()
    rows = _essay().bench(c, eid)
    return {"total": len(rows), "results": _with_names(c, rows[:limit])}


@app.get("/api/essays/{eid}/replace/{photo_id}")
def essay_replace(eid: int, photo_id: int):
    """Alternatives from the bench for one photo's spot."""
    _essay_row(eid)
    c = _lib().con()
    return _with_names(c, _essay().replacements(c, eid, photo_id))


class RechooseIn(BaseModel):
    brief: dict


@app.post("/api/essays/{eid}/rechoose")
def essay_rechoose(eid: int, body: RechooseIn):
    """Choose again with a changed brief; locked photos stay where they are."""
    _essay_row(eid)
    try:
        note = _essay().rechoose(_lib().con(), eid, body.brief)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"note": note}


@app.get("/api/essays/{eid}/leaveout")
def essay_leaveout(eid: int, target: int):
    c, es = _lib().con(), _essay()
    _essay_row(eid)
    return es.leave_out(c, [i["photo_id"] for i in es.items(c, eid)], target)


@app.get("/api/essays/{eid}/fill")
def essay_fill(eid: int, position: int):
    _essay_row(eid)
    return _essay().fill_gap(_lib().con(), eid, position)


class VersionIn(BaseModel):
    name: str


@app.post("/api/essays/{eid}/versions")
def essay_version_save(eid: int, body: VersionIn):
    _essay_row(eid)
    return {"id": _essay().save_version(_lib().con(), eid, body.name.strip() or "Version")}


@app.post("/api/essays/{eid}/versions/{vid}/restore")
def essay_version_restore(eid: int, vid: int):
    try:
        _essay().restore_version(_lib().con(), eid, vid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.delete("/api/essays/{eid}/versions/{vid}")
def essay_version_delete(eid: int, vid: int):
    c = _lib().con()
    c.execute("DELETE FROM essay_versions WHERE id=? AND essay_id=?", (vid, eid))
    c.commit()
    return {"ok": True}


class EssayExportIn(BaseModel):
    size: str = "web"
    pdf: bool = True


@app.post("/api/essays/{eid}/export")
def essay_export(eid: int, body: EssayExportIn):
    """Numbered JPGs in order (background job; waits for offline drives) + optional contact sheet."""
    from .library import essay_out
    _essay_row(eid)
    job_id = uuid.uuid4().hex[:8]
    job = jobs[job_id] = {"kind": "essay-export", "label": f"Exporting “{_essay_row(eid)['name']}”", "total": 0, "done": 0, "current": "", "waiting": [], "outputs": [],
                          "folder": None, "pdf": None, "error": None, "finished": False, "cancel": False}

    def work():
        try:
            c = _lib().con()
            folder = essay_out.run_export(c, eid, body.size, job=job, cancelled=lambda: job["cancel"])
            if folder and body.pdf and not job["cancel"]:
                job["current"] = "contact sheet"
                job["pdf"] = str(essay_out.contact_sheet(c, eid, dst=folder / "00_contact-sheet.pdf"))
        except Exception as e:  # report to the page instead of dying silently
            job["error"] = str(e)
        job["current"] = ""
        job["finished"] = True

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


class BookIn(BaseModel):
    size: str = "a4-portrait"
    layout: str = "border"
    cover: bool = True
    captions: bool = True
    page_numbers: bool = True
    index: bool = True
    bleed: bool = False
    cover_photo: int | None = None
    heroes: bool = False
    printing: str = "screen"


@app.post("/api/essays/{eid}/book")
def essay_book(eid: int, body: BookIn):
    """A print-ready book / zine PDF (background job; waits for offline drives)."""
    from .library import essay_book as eb
    _essay_row(eid)
    if body.printing not in eb.PRINTINGS:
        raise HTTPException(400, "unknown way of printing")
    if body.size not in eb.SIZES:
        raise HTTPException(400, "unknown page size")
    job_id = uuid.uuid4().hex[:8]
    job = jobs[job_id] = {"kind": "book", "label": f"Book PDF of “{_essay_row(eid)['name']}”", "total": 0, "done": 0, "current": "", "waiting": [], "outputs": [], "folder": None,
                          "pdf": None, "error": None, "finished": False, "cancel": False}

    def work():
        try:
            eb.make_book(_lib().con(), eid, size=body.size, layout=body.layout, cover=body.cover,
                         captions=body.captions, page_numbers=body.page_numbers, index=body.index,
                         bleed=body.bleed, cover_photo=body.cover_photo, heroes=body.heroes, job=job,
                         cancelled=lambda: job["cancel"], printing=body.printing)
        except Exception as e:
            job["error"] = str(e)
        job["current"] = ""
        job["finished"] = True

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


@app.post("/api/essays/{eid}/book_preview")
def essay_book_preview(eid: int, body: BookIn):
    """Small versions of every book page (cover, spreads, hero blanks, index), from thumbnails."""
    import base64
    from .library import essay_book as eb
    _essay_row(eid)
    if body.printing not in eb.PRINTINGS:
        raise HTTPException(400, "unknown way of printing")
    if body.size not in eb.SIZES:
        raise HTTPException(400, "unknown page size")
    pages = eb.make_book(_lib().con(), eid, size=body.size, layout=body.layout, cover=body.cover,
                         captions=body.captions, page_numbers=body.page_numbers, index=body.index,
                         bleed=body.bleed, cover_photo=body.cover_photo, heroes=body.heroes, preview=True,
                         printing=body.printing)
    return {"pages": [{"kind": p["kind"], "page": p["page"],
                       "src": "data:image/jpeg;base64," + base64.b64encode(p["jpeg"]).decode()} for p in pages]}


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "unknown job")
    jobs[job_id]["cancel"] = True
    return {"ok": True}


@app.get("/api/essays/{eid}/plan")
def essay_plan(eid: int):
    """What an export would use for each photo, and which drives it needs."""
    from .library import essay_out
    _essay_row(eid)
    return essay_out.plan(_lib().con(), eid)


@app.post("/api/essays/{eid}/pdf")
def essay_pdf(eid: int):
    """The contact sheet on its own (works with the drives unplugged: it uses thumbnails)."""
    from .library import essay_out
    _essay_row(eid)
    path = essay_out.contact_sheet(_lib().con(), eid)
    _reveal(path, open_file=True)
    return {"path": str(path)}


def _reveal(path, open_file=False):
    """Open (or show in Finder) something the app wrote under ~/Pictures/Pyro Lab Essays."""
    import subprocess
    from .library import essay_out
    p = Path(path).resolve()
    if essay_out.OUT_DIR.resolve() not in p.parents:
        raise HTTPException(400, "can only show the app's own essay exports")
    subprocess.run(["open", str(p)] if open_file else ["open", "-R", str(p)], check=False)


class RevealIn(BaseModel):
    path: str


@app.post("/api/essays/reveal")
def essay_reveal(body: RevealIn):
    _reveal(body.path)
    return {"ok": True}


@app.post("/api/essays/open")
def essay_open(body: RevealIn):
    """Open a PDF the app made (e.g. the book) in Preview."""
    _reveal(body.path, open_file=True)
    return {"ok": True}


# --- slideshow --------------------------------------------------------------------------------
# Full-screen slides look exactly like the exported photos (graded JPG, else RAW + grade/look + crop),
# cached in LIBRARY_DIR/views/slides. Offline drives fall back to the essay thumbnail.

_slide_locks: dict = {}
_slide_warming: set = set()


def _slide_dir():
    from .library import LIBRARY_DIR
    return LIBRARY_DIR / "views" / "slides"


def _slide_file(eid, pid):
    from .library import essay_out
    with _slide_locks.setdefault(pid, threading.Lock()):        # warm-up and page asking at once: render once
        return essay_out.slide(_lib().con(), eid, pid, _slide_dir())


@app.get("/api/essays/{eid}/slide/{photo_id}")
def essay_slide(eid: int, photo_id: int, pair: int | None = None):
    """One slide; with `pair`, the two photos of a pair side by side."""
    _essay_row(eid)
    try:
        dst = _slide_file(eid, photo_id)
        if pair is not None and dst is not None:
            other = _slide_file(eid, pair)
            from .library import essay_out
            dst = essay_out.pair_slide(dst, other, _slide_dir()) if other is not None else dst
    except Exception:
        dst = None
    if dst is None:
        return essay_thumb(photo_id)
    return FileResponse(dst, media_type="image/jpeg", headers=_RECHECK)


@app.post("/api/essays/{eid}/slides/warm")
def essay_slides_warm(eid: int, start: int = 0):
    """Prepare every slide in the background, from `start` on, then the ones before it."""
    from .library import essay
    _essay_row(eid)
    ids = [i["photo_id"] for i in essay.items(_lib().con(), eid)]
    if eid in _slide_warming:
        return {"ok": True, "count": len(ids)}
    _slide_warming.add(eid)
    order = ids[start:] + ids[:start]

    def work():
        try:
            for pid in order:
                try:
                    _slide_file(eid, pid)
                except Exception:
                    pass
        finally:
            _slide_warming.discard(eid)

    threading.Thread(target=work, daemon=True).start()
    return {"ok": True, "count": len(ids)}


@app.get("/api/essays/thumb/{photo_id}")
def essay_thumb(photo_id: int):
    """The essay's view of a photo (graded JPG if any, else RAW preview with crop)."""
    es = _essay()
    r = _lib().con().execute("SELECT thumb FROM essay_features WHERE photo_id=?", (photo_id,)).fetchone()
    if r and r[0] and (es.ESSAY_THUMBS / r[0]).exists():
        return FileResponse(es.ESSAY_THUMBS / r[0], media_type="image/jpeg", headers=_RECHECK)
    return library_thumb(photo_id)


# --- quitting --------------------------------------------------------------------------------
# Quit button in the header, and (when started from the Mac app) a quiet stop once no app page has
# been open for a while — never while a scan, export, book or upload is still running.

_last_seen = [0.0]
AUTO_STOP_MINUTES = 10


@app.middleware("http")
async def _note_activity(request, call_next):
    import time as _t
    _last_seen[0] = _t.time()                 # any request from an open page (pages poll every few seconds)
    return await call_next(request)


def _busy():
    from .library import importer
    return bool(_lib().job.get("running")) or bool(importer.job.get("running")) or any(not j.get("finished", True) for j in list(jobs.values()))


def _stop_soon():
    import os
    threading.Timer(0.5, lambda: os._exit(0)).start()


@app.get("/api/ping")
def ping():
    """Open pages call this every minute (even in a background tab) so the auto-stop knows."""
    return {"ok": True}


@app.post("/api/quit")
def quit_app(force: bool = False):
    """Stop Pyro Lab (the page says what is still running unless force)."""
    if _busy() and not force:
        return {"ok": False, "busy": [a["label"] for a in activity() if not a["finished"]]}
    print("Pyro Lab: quit from the app.")
    _stop_soon()
    return {"ok": True}


def _auto_stop_watch():
    import time as _t
    before = _t.time()
    while True:
        _t.sleep(30)
        now = _t.time()
        if now - before > 90:                 # the Mac was asleep: the open window couldn't ping meanwhile —
            _last_seen[0] = now               # start counting again instead of stopping under it
        before = now
        if now - _last_seen[0] > AUTO_STOP_MINUTES * 60 and not _busy():
            print(f"Pyro Lab: no app page open for {AUTO_STOP_MINUTES} minutes — stopping.", flush=True)
            _stop_soon()
            return


def run(folder=None, port=8765, open_browser=True, auto_stop=False):
    import time as _t
    import uvicorn
    _last_seen[0] = _t.time()
    if auto_stop:
        threading.Thread(target=_auto_stop_watch, daemon=True).start()
    _lib().warm_model()
    if folder:
        set_folder(FolderIn(folder=folder))
    url = f"http://127.0.0.1:{port}"
    print(f"Pyro Lab {__version__} running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
