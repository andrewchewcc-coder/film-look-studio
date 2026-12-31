"""Getting an essay out: a PDF contact sheet and the photos in order as 01_title.jpg.

Everything is written to ~/Pictures/Pyro Lab Essays (the internal disk), never next
to the originals. Graded photos keep their grade (the newest graded JPG, resized); photos not
graded yet are rendered from the RAW with the essay's look and their crop. The contact sheet
uses the cached thumbnails, so it works with the drives unplugged; the export waits for them.
"""
import os
import re
import time
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import drives, essay

from filmlook import APP_NAME, OLD_NAME, app_folder

OUT_DIR = Path(os.environ["FILMLOOK_ESSAYS"]) if os.environ.get("FILMLOOK_ESSAYS") else \
    app_folder(Path.home() / "Pictures" / f"{APP_NAME} Essays", Path.home() / "Pictures" / f"{OLD_NAME} Essays")
SIZES = {"web": 2048, "large": 3000, "full": None, "small": 1080}


def safe_name(text, limit=60):
    """A file/folder name that works everywhere: letters, digits, spaces, - and _."""
    t = re.sub(r"[^\w\- ]+", "", text, flags=re.UNICODE).strip()
    t = re.sub(r"\s+", " ", t)
    return t[:limit].strip() or "untitled"


def file_name(index, count, title, stem):
    digits = max(2, len(str(count)))
    slug = safe_name(title or stem).replace(" ", "-")
    return f"{index:0{digits}d}_{slug}.jpg"


def plan(con, essay_id):
    """One entry per photo in order: where its full-size source is and whether it's online."""
    return plan_photos(con, [(it["photo_id"], it["title"]) for it in essay.items(con, essay_id)])


def plan_photos(con, photos):
    """The same for any photos: [(photo id, title)]."""
    from .search import _STALE
    mounts = drives.online_mounts(con)
    names = {r["id"]: r["name"] for r in con.execute("SELECT id, name FROM drives")}
    out = []
    for n, (pid, title) in enumerate(photos, 1):
        prim = con.execute("""SELECT f.drive_id, f.rel_path, f.missing FROM photos p
                              JOIN files f ON f.id = p.primary_file_id WHERE p.id=?""", (pid,)).fetchone()
        exp = essay.export_row(con, pid)
        use = exp or prim
        kind = "graded" if exp else "raw"
        mount = mounts.get(use["drive_id"]) if use else None
        stale = bool(exp) and con.execute(f"SELECT 1 FROM photos p WHERE p.id=? AND {_STALE}", (pid,)).fetchone() is not None
        px = essay.long_side(exp) if exp else None
        out.append({"pos": n, "photo_id": pid, "title": title or "", "kind": kind, "stale": stale,
                    "px": px, "small": bool(px and px < essay.SMALL_PX),
                    "stem": Path(prim["rel_path"]).stem if prim else str(pid),
                    "src": str(Path(mount) / use["rel_path"]) if mount else None,
                    "drive": names.get(use["drive_id"]) if use else None,
                    "online": bool(mount) and not (use is prim and prim["missing"]),
                    "file": file_name(n, len(photos), title, Path(prim["rel_path"]).stem if prim else str(pid))})
    return out


def new_folder(name, parent=None):
    """A fresh folder for this export ("Name", else "Name 2", "Name 3"…): never overwrites."""
    parent = parent or OUT_DIR
    base = safe_name(name)
    for k in range(1, 1000):
        d = parent / (base if k == 1 else f"{base} {k}")
        if not d.exists():
            d.mkdir(parents=True)
            return d
    raise RuntimeError("too many exports of this essay")


def _resize(im, edge):
    if edge and max(im.size) > edge:
        im = im.copy()
        im.thumbnail((edge, edge), Image.LANCZOS)
    return im


def _own_recipe(src):
    """The grade you set for this photo in the Grade tab (not exported yet), as a recipe; or None."""
    from .. import edits, recipes
    g = edits.get_grade(src)
    if not g:
        return None
    try:
        base = recipes.load_look(g["look"])
    except KeyError:
        base = recipes.load_look(None)
    return recipes.apply_adjust(base, g["adjust"])


def export_one(item, recipe, edge, dst, quality=92):
    """Write one photo to `dst`. Graded JPGs are resized; RAWs are rendered with look + crop."""
    from .. import edits, engine
    src = Path(item["src"])
    if item["kind"] == "graded":
        im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
    else:                                     # your Grade-tab grade if you made one, else the essay's look
        im = Image.fromarray(engine.render_full(src, _own_recipe(src) or recipe, geom=edits.get(src)))
    _resize(im, edge).save(dst, "JPEG", quality=quality, subsampling=0, icc_profile=engine._SRGB_ICC)
    engine.copy_metadata(src, dst)
    return dst


def run_export(con, essay_id, size="web", job=None, cancelled=lambda: False, poll=3.0):
    """Export every photo in order into a new folder. Waits (polling) while a drive is offline.
    `job` is a dict updated for the page: total, done, current, waiting, folder, outputs."""
    from .. import trial
    trial.guard()
    from .. import recipes
    job = job if job is not None else {}
    e = con.execute("SELECT name, look FROM essays WHERE id=?", (essay_id,)).fetchone()
    edge = SIZES.get(size, SIZES["web"])
    items = plan(con, essay_id)
    job.update(total=len(items), done=0, current="", waiting=[], outputs=[], folder=None)
    while not all(i["online"] for i in items):       # full size needs the drives: wait for them
        job["waiting"] = sorted({i["drive"] or "a drive" for i in items if not i["online"]})
        if cancelled():
            job["waiting"] = []
            return None
        time.sleep(poll)
        items = plan(con, essay_id)
    job["waiting"] = []
    recipe = recipes.load_look(e["look"] or "neutral")
    folder = new_folder(e["name"])
    job["folder"] = str(folder)
    for it in items:
        if cancelled():
            break
        job["current"] = it["file"]
        export_one(it, recipe, edge, folder / it["file"])
        job["outputs"].append(it["file"])
        job["done"] += 1
    job["current"] = ""
    return folder


# --- contact sheet ----------------------------------------------------------------------------

def _font(size, bold=False):
    for path in (["/System/Library/Fonts/HelveticaNeue.ttc", "/System/Library/Fonts/Helvetica.ttc"]):
        try:
            return ImageFont.truetype(path, size, index=1 if bold else 0)
        except OSError:
            continue
    return ImageFont.load_default()


def contact_sheet(con, essay_id, dst=None, cols=4, rows=3, dpi=150):
    """A multi-page A4 landscape PDF: the photos in order with their numbers and titles."""
    e = con.execute("SELECT name, look FROM essays WHERE id=?", (essay_id,)).fetchone()
    items = plan(con, essay_id)
    feats = essay.ensure_features(con, [i["photo_id"] for i in items])
    W, H = int(11.69 * dpi), int(8.27 * dpi)
    margin, head, cap = int(0.45 * dpi), int(0.55 * dpi), int(0.42 * dpi)
    gap = int(0.18 * dpi)
    cw = (W - 2 * margin - (cols - 1) * gap) // cols
    ch = (H - 2 * margin - head - rows * cap - (rows - 1) * gap) // rows
    f_title, f_small, f_num = _font(int(0.2 * dpi), True), _font(int(0.1 * dpi)), _font(int(0.13 * dpi), True)
    per = cols * rows
    npages = max(1, -(-len(items) // per))
    pages = []
    for pg in range(npages):
        page = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(page)
        d.text((margin, margin), e["name"], fill="#111", font=f_title)
        info = f"{len(items)} photos  ·  {datetime.now():%d %b %Y}  ·  page {pg + 1} of {npages}"
        d.text((W - margin, margin + int(0.06 * dpi)), info, fill="#777", font=f_small, anchor="ra")
        for k, it in enumerate(items[pg * per:(pg + 1) * per]):
            r, c = divmod(k, cols)
            x = margin + c * (cw + gap)
            y = margin + head + r * (ch + cap + gap)
            thumb = (feats.get(it["photo_id"]) or {}).get("thumb")
            tp = essay.ESSAY_THUMBS / thumb if thumb else None
            if tp is None or not tp.exists():
                tp = essay.display_source(con, it["photo_id"])[1]
            if tp and Path(tp).exists():
                im = ImageOps.exif_transpose(Image.open(tp)).convert("RGB")
                im.thumbnail((cw, ch), Image.LANCZOS)
                page.paste(im, (x + (cw - im.width) // 2, y + (ch - im.height)))
            else:
                d.rectangle([x, y, x + cw, y + ch], outline="#ccc")
                d.text((x + cw // 2, y + ch // 2), "no preview", fill="#999", font=f_small, anchor="mm")
            ty = y + ch + int(0.06 * dpi)
            d.text((x, ty), f"{it['pos']:02d}", fill="#111", font=f_num)
            label = it["title"] or it["stem"]
            d.text((x + int(0.32 * dpi), ty + int(0.02 * dpi)), _fit(d, label, f_small, cw - int(0.34 * dpi)),
                   fill="#333" if it["title"] else "#888", font=f_small)
            d.text((x + int(0.32 * dpi), ty + int(0.17 * dpi)), "graded" if it["kind"] == "graded" else "",
                   fill="#a07a1e", font=f_small)
        pages.append(page)
    if dst is None:
        from .. import trial
        trial.guard()
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        dst = OUT_DIR / f"{safe_name(e['name'])} – contact sheet.pdf"
    pages[0].save(dst, "PDF", resolution=dpi, save_all=True, append_images=pages[1:])
    return Path(dst)


def _fit(d, text, font, width):
    if d.textlength(text, font=font) <= width:
        return text
    while text and d.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


SLIDE_EDGE = 2560          # big enough for a full-screen Retina display, small enough to load fast


def slide_key(con, item, look):
    """What the slide's picture depends on: the graded JPG it comes from, or the RAW + its grade/look + crop."""
    import hashlib
    import json
    from .. import edits
    exp = essay.full_export(con, item["photo_id"], drives.online_mounts(con))
    if exp is not None:
        parts = ["graded", str(exp), Path(exp).stat().st_mtime]
    else:
        src = item["src"]
        parts = ["raw", src, Path(src).stat().st_mtime, edits.get_grade(src) or look, edits.get(src)]
    return hashlib.sha1(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()[:12]


def slide(con, essay_id, photo_id, cache_dir, edge=SLIDE_EDGE):
    """A full-screen-size JPEG of one essay photo as exports show it (cached on the internal
    disk); a photo still on the light table (not in the essay) gets one too. None when the photo
    isn't in the library or its drive is offline."""
    from .. import engine, recipes
    from .essay_book import photo_image
    it = next((i for i in plan(con, essay_id) if i["photo_id"] == photo_id), None)
    if it is None and con.execute("SELECT 1 FROM photos WHERE id=?", (photo_id,)).fetchone():
        it = plan_photos(con, [(photo_id, "")])[0]
    if it is None or not it["online"]:
        return None
    look = con.execute("SELECT look FROM essays WHERE id=?", (essay_id,)).fetchone()["look"] or "neutral"
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    dst = cache_dir / f"{photo_id}_{slide_key(con, it, look)}.jpg"
    if dst.exists():
        return dst
    if essay.full_export(con, photo_id, drives.online_mounts(con)) is not None:
        im = photo_image(con, it, recipes.load_look(look), edge)        # the graded JPG, resized
    else:                                       # not graded yet: Grade's fast large render (seconds, not a full decode)
        from .. import edits, geometry, raw
        src = it["src"]
        geom = edits.get(src)
        W, H = geometry.output_size(*raw.full_size(src), geometry.normalise(geom))
        out_w = min(W, edge if W >= H else round(edge * W / H))
        im = engine.render_region(src, _own_recipe(src) or recipes.load_look(look), geom, [0, 0, 1, 1], out_w)
    tmp = dst.with_name(dst.stem + f".{time.time_ns()}.tmp")
    tmp.write_bytes(engine.jpeg_bytes(im, 88))
    tmp.replace(dst)
    return dst


def pair_slide(a_path, b_path, cache_dir, edge=SLIDE_EDGE):
    """Two slides side by side on black, the same height, as a pair is shown in the slideshow (cached)."""
    from PIL import Image
    a_path, b_path, cache_dir = Path(a_path), Path(b_path), Path(cache_dir)
    dst = cache_dir / f"pair_{a_path.stem}__{b_path.stem}.jpg"
    if dst.exists():
        return dst
    a, b = Image.open(a_path).convert("RGB"), Image.open(b_path).convert("RGB")
    W, H = edge, round(edge * 9 / 16)
    gap = round(W * 0.025)
    h = min(H, round((W - gap) / (a.width / a.height + b.width / b.height)))
    a = a.resize((max(1, round(a.width * h / a.height)), h), Image.LANCZOS)
    b = b.resize((max(1, round(b.width * h / b.height)), h), Image.LANCZOS)
    out = Image.new("RGB", (a.width + gap + b.width, h), (0, 0, 0))
    out.paste(a, (0, 0)); out.paste(b, (a.width + gap, 0))
    tmp = dst.with_name(dst.stem + f".{time.time_ns()}.tmp")
    out.save(tmp, "JPEG", quality=88)
    tmp.replace(dst)
    return dst
