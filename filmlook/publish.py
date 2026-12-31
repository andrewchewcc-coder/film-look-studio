"""Publishing photo essays to your WordPress site (e.g. andrewchewcc.com).

The app talks to WordPress itself through its REST API, signing in with an Application
Password (WordPress → Users → Profile → Application Passwords). The site address and
username are kept in the library folder; the application password only in the macOS Keychain.

The app only adds media and new *draft* posts, which you review and publish in WordPress
yourself. The one exception, chosen by Andrew on 21 Dec 2026: "Single frame" adds a photo to
the gallery on the live Single frames page, after a confirmation. It inserts one image block
and leaves every other character of the page as it was; nothing is ever removed.
"""
import base64
import html
import json
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .library import LIBRARY_DIR

SETTINGS = LIBRARY_DIR / "publish.json"
KEYCHAIN_SERVICE = "Film Look Studio – WordPress"
TIMEOUT = 30


# --- settings and the Keychain ----------------------------------------------------------------

def normalise_site(text):
    """'andrewchewcc.com' / 'http://andrewchewcc.com/wp-admin' -> 'https://andrewchewcc.com'."""
    t = (text or "").strip()
    if not t:
        return ""
    if "://" not in t:
        t = "https://" + t
    u = urllib.parse.urlparse(t)
    path = u.path.split("/wp-admin")[0].split("/wp-json")[0].rstrip("/")
    return f"https://{u.netloc}{path}" if u.netloc else ""


def load_settings():
    try:
        return json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}


def _account(s):
    return f"{s.get('user', '')}@{urllib.parse.urlparse(s.get('site', '')).netloc}"


def get_password(s=None):
    s = s or load_settings()
    if not s.get("site") or not s.get("user"):
        return None
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", _account(s), "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def save_settings(site, user, password=None):
    """Save the site and user; the password (if given) goes into the Keychain only."""
    from . import trial
    trial.guard()
    s = {"site": normalise_site(site), "user": (user or "").strip()}
    if not s["site"] or not s["user"]:
        raise ValueError("Enter your website address and WordPress username.")
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=2))
    if password:
        pw = password.strip()
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", _account(s),
                            "-l", KEYCHAIN_SERVICE, "-w", pw], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("Couldn't save the password in the Keychain: " + (r.stderr.strip() or "unknown error"))
    return s


def forget():
    """Disconnect: remove the saved site and the Keychain password."""
    from . import trial
    trial.guard()
    s = load_settings()
    if s.get("site"):
        subprocess.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", _account(s)],
                       capture_output=True)
    try:
        SETTINGS.unlink()
    except OSError:
        pass


# --- talking to WordPress ---------------------------------------------------------------------

class WPError(Exception):
    pass


def _request(method, path, s=None, password=None, data=None, headers=None, query=None, raw=None):
    if method != "GET":
        from . import trial
        trial.guard()
    s = s or load_settings()
    password = password or get_password(s)
    if not s.get("site"):
        raise WPError("Not connected: enter your website in Publish settings.")
    if not password:
        raise WPError("No application password saved yet: add it in Publish settings.")
    url = f"{s['site']}/wp-json/{path.lstrip('/')}"
    if query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
    token = base64.b64encode(f"{s['user']}:{password.replace(' ', '')}".encode()).decode()
    h = {"Authorization": f"Basic {token}", "Accept": "application/json", "User-Agent": "PyroLab/0.1"}
    h.update(headers or {})
    body = raw
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            text = r.read().decode() or "null"
            return json.loads(text)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode())
            msg = detail.get("message") or str(detail)
            code = detail.get("code", "")
        except Exception:
            msg, code = e.reason, ""
        if e.code in (401, 403) and code in ("incorrect_password", "invalid_username", "rest_not_logged_in", ""):
            raise WPError("WordPress didn't accept the username or application password. Check both "
                          "(the username is your WordPress login name, not your email, unless you log in with email).")
        raise WPError(f"WordPress said: {msg} ({e.code})")
    except urllib.error.URLError as e:
        raise WPError(f"Couldn't reach {s['site']}: {e.reason}. Check the address and your internet connection.")


def test_connection(s=None, password=None):
    """Who you are on the site, what you may do, and the post categories (for choosing a gallery)."""
    me = _request("GET", "wp/v2/users/me", s, password, query={"context": "edit"})
    caps = me.get("capabilities") or {}
    cats = _request("GET", "wp/v2/categories", s, password, query={"per_page": 100, "_fields": "id,name,count"})
    return {"ok": True, "name": me.get("name") or me.get("slug"), "can_upload": bool(caps.get("upload_files")),
            "can_post": bool(caps.get("edit_posts")), "can_publish": bool(caps.get("publish_posts")),
            "categories": [{"id": c["id"], "name": c["name"], "count": c.get("count", 0)} for c in cats]}


# --- building and uploading a draft post --------------------------------------------------------

# Two gallery styles, each copied from one of your posts so new essays look the same:
#   carousel  — Spectra Image Gallery, one photo at a time, full size, lightbox, soft shadow
#               (from "Fire Dragon Festival 2026", your newest layout; the default)
#   slideshow — Visual Portfolio fade slider with bullets + 10 thumbnails in a Spectra container
#               at 89% width (from "A Morning Walk at Bedok Jetty")
GALLERY_STYLES = ("carousel", "slideshow")
SPECTRA_SIZES = ("thumbnail", "medium", "large", "vp_sm", "vp_md", "vp_lg", "vp_xl")   # the sizes your gallery lists
SPECTRA_GALLERY = {
    "classMigrate": True, "readyToRender": True, "tileSize": 395, "feedLayout": "carousel",
    "imageDisplayCaption": False, "galleryImageSize": "full", "imageClickEvent": "lightbox",
    "columnsDesk": 1, "columnsMob": 1, "paginateColor": "", "imageBoxShadowColor": "rgb(0 0 0 / 15%)",
    "imageBoxShadowHOffset": 3, "imageBoxShadowVOffset": 8, "imageBoxShadowBlur": 12, "imageBoxShadowSpread": 0,
    "imageBorderTopWidth": 0, "imageBorderLeftWidth": 0, "imageBorderRightWidth": 0, "imageBorderBottomWidth": 0,
    "imageBorderStyle": "none",
}
VP_SETTINGS = {
    "align": "wide", "content_source": "images", "images_titles_source": "none",
    "images_descriptions_source": "none", "items_count": -1, "layout": "slider", "slider_effect": "fade",
    "slider_autoplay_hover_pause": True, "slider_items_height_type": "auto", "slider_loop": True,
    "slider_arrows": False, "slider_bullets": True, "slider_thumbnails": True,
    "slider_thumbnails_per_view_custom": 10, "items_style": "default",
    "items_click_action_popup_title_source": "item_title",
    "items_click_action_popup_description_source": "item_description", "filter": "default",
}
CONTAINER = {"innerContentWidth": "alignfull", "widthDesktop": 89, "minHeightDesktop": 310,
             "alignItemsDesktop": "stretch", "alignItemsTablet": "stretch", "alignItemsMobile": "stretch",
             "backgroundType": "color", "backgroundColor": "", "variationSelected": True, "isBlockRootParent": True,
             "widthSetByUser": True, "equalHeight": True, "containerBorderStyle": "none"}


def _block_id(n=8):
    import secrets
    return secrets.token_hex(n // 2)


def _paragraphs(text):
    out = []
    for p in (text or "").split("\n\n"):
        p = p.strip()
        if p:
            body = html.escape(p).replace("\n", "<br>")
            out.append(f"<!-- wp:paragraph -->\n<p>{body}</p>\n<!-- /wp:paragraph -->")
    return "\n\n".join(out)


def _spectra_gallery(media, captions):
    """Spectra Image Gallery carousel (a dynamic block: settings only, WordPress draws it)."""
    g = {"block_id": _block_id(8), **SPECTRA_GALLERY, "mediaIDs": [m["id"] for m in media],
         "imageDisplayCaption": bool(captions)}
    g["mediaGallery"] = [{"sizes": m.get("sizes") or {"full": {"url": m["url"]}}, "mime": "image/jpeg", "type": "image",
                          "subtype": "jpeg", "id": m["id"], "url": m["url"], "alt": m.get("alt", ""),
                          "link": m.get("link", ""), "caption": m["title"] if captions else ""} for m in media]
    return f"<!-- wp:uagb/image-gallery {json.dumps(g)} /-->"


def post_content(intro, media, closing="", captions=False, style="carousel"):
    """The post's blocks: write-up, the gallery (carousel or slideshow, like your posts), closing text.
    media: [{"id", "url", "thumb", "title", "sizes", "alt", "link"}] in order."""
    if style != "slideshow":
        gallery = _spectra_gallery(media, captions)
        return "\n\n".join(x for x in (_paragraphs(intro), gallery, _paragraphs(closing)) if x)
    vp = {"block_id": _block_id(6), **VP_SETTINGS}
    if captions:
        vp["images_titles_source"] = "title"           # show each photo's title (your caption)
    vp["images"] = [{"id": m["id"], "imgUrl": m["url"], "imgThumbnailUrl": m["thumb"] or m["url"], "title": m["title"]}
                    for m in media]
    cid = _block_id(8)
    container = {"block_id": cid, **CONTAINER}
    gallery = (f"<!-- wp:uagb/container {json.dumps(container)} -->\n"
               f'<div class="wp-block-uagb-container uagb-block-{cid} alignfull uagb-is-root-container">'
               f"<!-- wp:visual-portfolio/block {json.dumps(vp)} /--></div>\n<!-- /wp:uagb/container -->")
    return "\n\n".join(x for x in (_paragraphs(intro), gallery, _paragraphs(closing)) if x)


def prepare_image(con, item, recipe, edge, strip_gps, dst):
    """A web-size JPEG of one essay photo: the largest graded JPG, else the RAW with its grade + crop."""
    from .library import essay_book
    _save_web(essay_book.photo_image(con, item, recipe, edge), item["src"], strip_gps, dst)
    return dst


def _save_web(im, src, strip_gps, dst):
    """Save a web JPEG with the photo's own details (date, camera), without the GPS place if asked."""
    from . import engine
    im.save(dst, "JPEG", quality=90, subsampling=0, icc_profile=engine._SRGB_ICC)
    engine.copy_metadata(src, dst)
    exiftool = engine.exiftool_path()
    if exiftool:                    # WordPress dates a photo by EXIF CreateDate (DateTimeDigitized) only: fill it from the capture time
        subprocess.run([exiftool, "-q", "-q", "-overwrite_original", "-CreateDate<DateTimeOriginal",
                        *(["-gps:all=", "-xmp:geotag="] if strip_gps else []), str(dst)], check=False, capture_output=True)


def upload_media(path, title, alt, s=None, password=None, caption=None):
    """Upload one JPEG to the Media Library; returns {"id", "url", "thumb"}. A caption (if given)
    is the Media Library caption, which the theme prints under the photo."""
    from . import trial
    trial.guard()
    import urllib.parse as up
    data = Path(path).read_bytes()
    name = up.quote(Path(path).name)
    m = _request("POST", "wp/v2/media", s, password, raw=data,
                 headers={"Content-Type": "image/jpeg", "Content-Disposition": f'attachment; filename="{name}"'})
    _request("POST", f"wp/v2/media/{m['id']}", s, password, data={"title": title, "alt_text": alt, **({"caption": caption} if caption else {})})
    md = m.get("media_details") or {}
    sizes = md.get("sizes") or {}
    thumb = (sizes.get("large") or sizes.get("medium_large") or {}).get("source_url") or m["source_url"]
    def size(v):
        w, h = v.get("width") or 0, v.get("height") or 0
        return {"height": h, "width": w, "url": v.get("source_url"), "orientation": "landscape" if w >= h else "portrait"}
    spectra = {k: size(v) for k, v in sizes.items() if k in SPECTRA_SIZES}
    spectra["full"] = size({"source_url": m["source_url"], "width": md.get("width"), "height": md.get("height")})
    return {"id": m["id"], "url": m["source_url"], "thumb": thumb, "sizes": spectra, "alt": alt, "link": m.get("link", "")}


def web_name(item):
    """The uploaded file's name: the export name ("02_Looking-at-you.jpg") plus the camera-style date stem when the
    photo has one ("02_Looking-at-you_25-08-09-13-15-03.jpg"). The theme reads a frame's date from its file name first
    (then from the photo's EXIF, which WordPress doesn't always keep), and ignores names with long numbers as titles;
    the media title stays your title, so captions are unchanged."""
    import re
    f = Path(item["file"])
    stem = item.get("stem") or ""
    if re.search(r"(?<!\d)\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}(?!\d)", stem) and stem not in f.stem:
        return f"{f.stem}_{stem}{f.suffix}"
    return f.name


def upload_essay(con, essay_id, job=None, cancelled=lambda: False, poll=3.0):
    """Prepare the photos, upload them, and create a DRAFT post. Never edits or deletes anything.
    Returns {"post_id", "edit", "preview"}."""
    from . import trial
    trial.guard()
    import tempfile
    import time
    from datetime import datetime
    from . import recipes
    from .library import essay_out
    job = job if job is not None else {}
    s = load_settings()
    e = con.execute("SELECT name, look, source FROM essays WHERE id=?", (essay_id,)).fetchone()
    src = json.loads(e["source"] or "{}")
    pub = src.get("publish") or {}
    items = essay_out.plan(con, essay_id)
    if not items:
        raise WPError("This essay has no photos.")
    if not pub.get("category"):
        raise WPError("Choose a gallery (category) first.")
    job.update(total=len(items) * 2 + 1, done=0, current="", waiting=[], uploaded=[])
    while not all(i["online"] for i in items):
        job["waiting"] = sorted({i["drive"] or "a drive" for i in items if not i["online"]})
        if cancelled():
            return None
        time.sleep(poll)
        items = essay_out.plan(con, essay_id)
    job["waiting"] = []
    test_connection(s)                               # fail early, before preparing anything
    recipe = recipes.load_look(e["look"] or "neutral")
    size, strip = int(pub.get("size") or 2048), bool(pub.get("strip_gps", True))
    media, cover = [], pub.get("cover") or items[0]["photo_id"]
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for it in items:
            if cancelled():
                return None
            job["current"] = f"preparing {it['file']}"
            dst = Path(tmp) / web_name(it)
            prepare_image(con, it, recipe, size, strip, dst)
            files.append((it, dst))
            job["done"] += 1
        for it, dst in files:
            if cancelled():
                job["note"] = f"Stopped after uploading {len(media)} photo(s) to your Media Library (no post was created)."
                return None
            job["current"] = f"uploading {it['file']}"
            title = (it["title"] or it["stem"]).strip()
            alt = ((pub.get("alt") or {}).get(str(it["photo_id"])) or it["title"]
                   or f"{pub.get('title') or e['name']}, photo {it['pos']}")              # Claude's / yours, else a label
            m = upload_media(dst, title, alt, s)
            media.append({**m, "title": title if pub.get("captions") else it["stem"], "photo_id": it["photo_id"]})
            job["uploaded"].append(m["id"])
            job["done"] += 1
    job["current"] = "creating the draft post"
    featured = next((m["id"] for m in media if m["photo_id"] == cover), media[0]["id"])
    post = _request("POST", "wp/v2/posts", s, data={
        "title": pub.get("title") or e["name"], "status": "draft", "categories": [int(pub["category"])],
        "featured_media": featured, "format": "gallery",
        "content": post_content(pub.get("intro", ""), media, pub.get("closing", ""), bool(pub.get("captions")),
                                pub.get("gallery") or "carousel")})
    job["done"] += 1
    edit = f"{s['site']}/wp-admin/post.php?post={post['id']}&action=edit"
    preview = f"{s['site']}/?p={post['id']}&preview=true"
    pub.update(post_id=post["id"], link=edit, uploaded=datetime.now().isoformat(timespec="minutes"))
    src["publish"] = pub
    con.execute("UPDATE essays SET source=? WHERE id=?", (json.dumps(src), essay_id))
    con.commit()
    job["current"] = ""
    return {"post_id": post["id"], "edit": edit, "preview": preview}


# --- Single frames: one photo onto the live page ------------------------------------------------
# The theme's Single frames page (a WordPress PAGE, slug "single-frames") shows every image in the
# page's own gallery block, in that order, with the Media Library caption under it.

SINGLE_SLUG = "single-frames"
_GALLERY = re.compile(r"<!-- wp:gallery(?:\s+\{.*?\})?\s+-->.*?<!-- /wp:gallery -->", re.S)
_IMAGE_END = "<!-- /wp:image -->"


def single_page(s=None):
    """The Single frames page as WordPress stores it: {"id", "title", "link", "raw", "count"}."""
    r = _request("GET", "wp/v2/pages", s, query={"slug": SINGLE_SLUG, "context": "edit", "status": "publish"})
    if not r:
        raise WPError("Couldn't find a published page called “Single frames” on your website.")
    p = r[0]
    raw = (p.get("content") or {}).get("raw")
    if raw is None:
        raise WPError("This WordPress account isn't allowed to edit pages. Use an Administrator or Editor account.")
    return {"id": p["id"], "title": (p.get("title") or {}).get("raw") or "Single frames", "link": p.get("link", ""),
            "raw": raw, "count": len(page_images(raw))}


def page_images(raw):
    """Media ids of the photos on the page, in order."""
    return list(dict.fromkeys(int(x) for x in re.findall(r"\bwp-image-(\d+)", raw)))


def on_page(raw, stem):
    """Is a photo with this file name already on the page (WordPress may add -1, -scaled, -1024x683)?"""
    from .library.essay_out import safe_name
    name = re.escape(safe_name(stem).replace(" ", "-"))
    return re.search(rf"/(?:\d+_)?{name}(?:[-_.][^/\"]*)?\.jpe?g", raw, re.I) is not None


def add_to_gallery(raw, media, position="end"):
    """The page's content with one image block added to its gallery. Everything already there stays
    exactly as it was. Raises WPError if the gallery isn't one we can safely add to."""
    found = list(_GALLERY.finditer(raw))
    if not found:
        raise WPError("Your Single frames page has no Gallery block to add the photo to.")
    g = found[0] if position == "start" else found[-1]
    seg = g.group(0)
    fig = re.search(r"-->\s*<figure\b[^>]*wp-block-gallery[^>]*>", seg)
    if not fig or ("<img" in seg and _IMAGE_END not in seg):
        raise WPError("The gallery on your Single frames page is in an older format the app can't add to safely. "
                      "Open the page in WordPress, click the gallery, and choose the option to update or convert it.")
    at = fig.end() if position == "start" or _IMAGE_END not in seg else seg.rindex(_IMAGE_END) + len(_IMAGE_END)
    mid = int(media["id"])
    block = (f'<!-- wp:image {{"id":{mid},"sizeSlug":"large","linkDestination":"none"}} -->\n'
             f'<figure class="wp-block-image size-large"><img src="{html.escape(media["thumb"] or media["url"])}" '
             f'alt="{html.escape(media.get("alt") or "")}" class="wp-image-{mid}"/></figure>\n{_IMAGE_END}')
    at += g.start()
    before, after = raw[:at], raw[at:]
    return before + ("\n\n" if before.endswith(_IMAGE_END) else "") + block + \
        ("\n\n" if after.lstrip().startswith("<!-- wp:image") else "") + after


def _keep_copy(page):
    """The page's content before we change it, in the library folder (WordPress keeps revisions too)."""
    from datetime import datetime
    d = LIBRARY_DIR / "website-backups"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"single-frames {datetime.now():%Y-%m-%d %H%M%S}.html"
    f.write_text(page["raw"])
    return f


def _visible(link, url):
    """Does the public page show the photo yet? (A cache on the site may still serve the old page.)"""
    import time
    name = Path(urllib.parse.urlparse(url).path).stem
    for k in range(2):
        try:
            req = urllib.request.Request(link, headers={"User-Agent": "PyroLab/0.1"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                if name in r.read().decode(errors="replace"):
                    return True
        except (OSError, ValueError):
            pass
        if k == 0:
            time.sleep(2)
    return False


SMALL_EDGE = 1600          # his web host shows photos at 1600 px: anything smaller looks soft full screen


def single_item(con, photo_id):
    """The photo and exactly what would be sent: your latest work. That's the newest full-size exported JPG, or the
    RAW with your grade when you graded after that export (or never exported). `kind` says which; `src` is the
    file; `name` = the uploaded file's name (without .jpg) before `unique_name`."""
    from datetime import datetime
    from . import appsettings, edits, geometry, raw, recipes
    from .library import drives, essay, essay_out
    it = essay_out.plan_photos(con, [(photo_id, "")])[0]
    prim = con.execute("""SELECT f.drive_id, f.rel_path, f.missing FROM photos p JOIN files f ON f.id = p.primary_file_id
                          WHERE p.id=?""", (photo_id,)).fetchone()
    if not prim:
        raise WPError("That photo isn't in your library any more.")
    mounts = drives.online_mounts(con)
    orig = Path(mounts[prim["drive_id"]]) / prim["rel_path"] if prim["drive_id"] in mounts and not prim["missing"] else None
    orig = orig if orig and orig.exists() else None
    exp = essay.full_export(con, photo_id, mounts)
    grade = edits.get_grade(orig) if orig else None
    if orig and (exp is None and (it["kind"] == "raw" or it["online"]) or it["stale"] and grade):
        look = grade["look"] if grade else appsettings.load()["default_look"]
        try:
            look = recipes.load_look(look)["name"]
        except KeyError:
            look = "neutral"
        it.update(kind="raw", src=str(orig), online=True, newer=bool(exp), stale=False, look=look,
                  name=f"{it['stem']}_{recipes.slug(look)}", date=None,
                  size=list(geometry.output_size(*raw.full_size(orig), edits.get(orig))))
    elif exp:
        from PIL import Image
        with Image.open(exp) as im:
            size = list(im.size)
        it.update(kind="graded", src=str(exp), newer=False, look=None, size=size,
                  name=exp.stem if it["stem"].lower() in exp.stem.lower() else f"{it['stem']}_{exp.stem}",
                  date=datetime.fromtimestamp(exp.stat().st_mtime).isoformat(timespec="minutes"))
    else:
        it.update(online=False, newer=False, look=None, size=None, name=it["stem"], date=None)
    it["name"] = essay_out.safe_name(it["name"], 120).replace(" ", "-")
    it["small"] = bool(it["size"]) and max(it["size"]) < SMALL_EDGE
    return it


def single_image(it, edge):
    """The picture `single_item` describes, no larger than `edge`."""
    from PIL import Image, ImageOps
    from . import appsettings, edits, engine, geometry, raw, recipes
    from .library import essay_out
    if it["kind"] == "graded":
        im = Image.open(it["src"])
        im.draft("RGB", (edge, edge))
        im = ImageOps.exif_transpose(im).convert("RGB")
    else:
        src = Path(it["src"])
        recipe, geom = essay_out._own_recipe(src) or recipes.load_look(appsettings.load()["default_look"]), edits.get(src)
        if edge <= 1200:                                      # the box's preview: Grade's fast render
            W, H = geometry.output_size(*raw.full_size(src), geom)
            im = engine.render_region(src, recipe, geom, [0, 0, 1, 1], min(W, edge if W >= H else round(edge * W / H)))
        else:
            im = Image.fromarray(engine.render_full(src, recipe, geom=geom))
    if max(im.size) > edge:
        im.thumbnail((edge, edge), Image.LANCZOS)
    return im


def _names_file():
    return LIBRARY_DIR / "website-names.json"


def _used_names():
    try:
        return set(json.loads(_names_file().read_text()))
    except (OSError, ValueError):
        return set()


def unique_name(name, raw):
    """`name`, or name-2, name-3… if a photo with that name was ever sent, even one deleted since: browsers keep
    a photo for days by its address, so a new photo at an old address would show the old one."""
    used = {u.lower() for u in _used_names()}
    taken = lambda n: n.lower() in used or re.search(rf"/{re.escape(n)}(?:-\d+x\d+|-scaled)?\.jpe?g", raw, re.I)
    sep = "-" if "_" in name else "_"                        # 24-03-21-10-42-22-2 would read as another photo's number
    k, n = 2, name
    while taken(n):
        n, k = f"{name}{sep}{k}", k + 1
    return n


def _remember_name(name):
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    _names_file().write_text(json.dumps(sorted(_used_names() | {name}), indent=0))


def upload_single(con, photo_id, caption="", alt="", position="end", size=2048, strip_gps=True, job=None,
                  cancelled=lambda: False):
    """Upload one photo and add it to the live Single frames page. Returns {"media_id", "link", "edit", "visible"}."""
    from . import trial
    trial.guard()
    import tempfile
    job = job if job is not None else {}
    job.update(total=4, done=0, current="checking your Single frames page")
    s = load_settings()
    it = single_item(con, photo_id)
    if not it["online"]:
        raise WPError(f"Plug in {it['drive'] or 'the drive with this photo'} first.")
    page = single_page(s)
    add_to_gallery(page["raw"], {"id": 0, "url": "", "thumb": ""}, position)       # can we? before uploading anything
    caption, alt = (caption or "").strip(), (alt or "").strip()
    with tempfile.TemporaryDirectory() as tmp:
        job.update(done=1, current="preparing the photo")
        name = unique_name(it["name"], page["raw"])            # starts with the photo's number: the theme reads the date from it
        dst = Path(tmp) / f"{name}.jpg"
        _save_web(single_image(it, int(size)), it["src"], strip_gps, dst)
        if cancelled():
            return None
        job.update(done=2, current="uploading the photo")
        m = upload_media(dst, name, alt or caption, s, caption=caption)
        _remember_name(name)
    job["uploaded"] = [m["id"]]
    if cancelled():
        job["note"] = "The photo is in your Media Library, but wasn't added to the page."
        return None
    job.update(done=3, current="adding it to the page")
    page = single_page(s)                                   # again: you may have edited it meanwhile
    new = add_to_gallery(page["raw"], m, position)
    _keep_copy(page)
    _request("POST", f"wp/v2/pages/{page['id']}", s, data={"content": new})
    job["changed"] = True
    want, have = page_images(new), page_images(single_page(s)["raw"])
    if have != want:
        raise WPError("The page was saved, but WordPress changed the gallery on the way. Please check the page.")
    job.update(done=4, current="")
    return {"media_id": m["id"], "link": page["link"], "count": len(have), "visible": _visible(page["link"], m["url"]),
            "edit": f"{s['site']}/wp-admin/post.php?post={page['id']}&action=edit"}


# --- The Publish tab's list -----------------------------------------------------------------------
# Essays: essays.source.publish_ready = when it was sent to Publish (False = taken off the list; missing = never sent,
# or sent on as a draft). Single frames: table publish_frames, one row per photo; live_at = added to the live page.

def set_ready(con, essay_id, on):
    from datetime import datetime
    src = json.loads(con.execute("SELECT source FROM essays WHERE id=?", (essay_id,)).fetchone()["source"] or "{}")
    if on is None:
        src.pop("publish_ready", None)
    elif not on:
        src["publish_ready"] = False
    elif not src.get("publish_ready"):
        src["publish_ready"] = datetime.now().isoformat(timespec="minutes")
    con.execute("UPDATE essays SET source=? WHERE id=?", (json.dumps(src), essay_id))
    con.commit()


def add_frames(con, photo_ids, captions=None):
    """Put photos on the Single frames list. Returns how many are new there; a photo already live comes back as waiting."""
    from datetime import datetime
    now, n = datetime.now().isoformat(), 0
    last = con.execute("SELECT position FROM publish_frames ORDER BY added_at DESC, rowid DESC LIMIT 1").fetchone()
    for pid in dict.fromkeys(photo_ids):
        if not con.execute("SELECT 1 FROM photos WHERE id=?", (pid,)).fetchone():
            continue
        cap = ((captions or {}).get(pid) or "").strip()[:200]
        row = con.execute("SELECT live_at, caption FROM publish_frames WHERE photo_id=?", (pid,)).fetchone()
        if row and row["live_at"] is None:
            if cap and not row["caption"]:
                con.execute("UPDATE publish_frames SET caption=? WHERE photo_id=?", (cap, pid))
            continue
        con.execute("""INSERT INTO publish_frames (photo_id, caption, position, added_at) VALUES (?,?,?,?)
                       ON CONFLICT(photo_id) DO UPDATE SET live_at=NULL, added_at=excluded.added_at,
                       caption=CASE WHEN excluded.caption<>'' THEN excluded.caption ELSE caption END""",
                    (pid, cap, last["position"] if last else "end", now))
        n += 1
    con.commit()
    return n


def save_frame(con, photo_id, **k):
    for c in ("caption", "alt", "position", "strip_gps"):
        if c in k:
            v = k[c]
            con.execute(f"UPDATE publish_frames SET {c}=? WHERE photo_id=?",
                        (int(v) if c == "strip_gps" else v.strip()[:250], photo_id))
    con.commit()


def remove_frame(con, photo_id):
    con.execute("DELETE FROM publish_frames WHERE photo_id=?", (photo_id,))
    con.commit()


def frame_live(con, photo_id, caption, link, media_id=None):
    from datetime import datetime
    add_frames(con, [photo_id])
    con.execute("UPDATE publish_frames SET caption=?, live_at=?, link=?, media_id=? WHERE photo_id=?",
                ((caption or "").strip(), datetime.now().isoformat(timespec="minutes"), link, media_id, photo_id))
    con.commit()


def queue(con):
    """Everything the Publish tab lists, from this library only (no website, no reading of photos)."""
    from . import edits
    from .library import essay_out
    es = []
    for e in con.execute("SELECT id, name, source FROM essays ORDER BY updated_at DESC").fetchall():
        src = json.loads(e["source"] or "{}")
        pub, ready = src.get("publish") or {}, src.get("publish_ready")
        if not ready and not pub.get("post_id"):
            continue
        its = con.execute("SELECT photo_id, title, paired FROM essay_items WHERE essay_id=? ORDER BY pos", (e["id"],)).fetchall()
        es.append({"id": e["id"], "name": e["name"], "count": len(its), "pairs": sum(1 for i in its if i["paired"]),
                   "untitled": sum(1 for i in its if not (i["title"] or "").strip()), "cover": [i["photo_id"] for i in its[:2]],
                   "ready": ready, "post_id": pub.get("post_id"), "link": pub.get("link"), "uploaded": pub.get("uploaded"),
                   "title": pub.get("title") or e["name"]})
    rows = con.execute("""SELECT q.*, p.capture_time, fo.rel_path AS folder FROM publish_frames q JOIN photos p ON p.id = q.photo_id
                          LEFT JOIN files f ON f.id = p.primary_file_id LEFT JOIN folders fo ON fo.id = p.folder_id
                          ORDER BY q.added_at DESC, q.rowid""").fetchall()
    plan = {x["photo_id"]: x for x in essay_out.plan_photos(con, [(r["photo_id"], "") for r in rows])}
    frames = []
    for r in rows:
        x = plan[r["photo_id"]]
        g = edits.get_grade(Path(x["src"])) if x["kind"] == "raw" and x["online"] else None
        frames.append({"id": r["photo_id"], "stem": x["stem"], "time": r["capture_time"], "shoot": Path(r["folder"] or "").name,
                       "caption": r["caption"], "alt": r["alt"], "position": r["position"], "strip_gps": bool(r["strip_gps"]),
                       "graded": "export" if x["kind"] == "graded" else "app" if g else None, "online": x["online"],
                       "drive": x["drive"], "live": r["live_at"], "link": r["link"]})
    return {"essays": es, "frames": frames}


def post_states(con):
    """{essay id: {"status", "link", "date"}} for the posts made from essays; status "gone" = not on the website any more
    (deleted, or in the Bin). Reads only."""
    posts = {}
    for e in con.execute("SELECT id, source FROM essays").fetchall():
        pid = ((json.loads(e["source"] or "{}")).get("publish") or {}).get("post_id")
        if pid:
            posts[e["id"]] = int(pid)
    if not posts:
        return {}
    ids = sorted(set(posts.values()))
    got = {}
    for k in range(0, len(ids), 100):
        for p in _request("GET", "wp/v2/posts", query={"include": ",".join(map(str, ids[k:k + 100])), "per_page": 100,
                                                       "status": "any", "context": "edit", "_fields": "id,status,link,date"}) or []:
            got[p["id"]] = {"status": p["status"], "link": p["link"], "date": p.get("date")}
    return {eid: got.get(pid) or {"status": "gone", "link": None, "date": None} for eid, pid in posts.items()}


def frames_on_page(con):
    """[photo ids] of the single frames sent from here that are still on the page. Reads only."""
    rows = con.execute("SELECT photo_id, media_id FROM publish_frames WHERE live_at IS NOT NULL AND media_id IS NOT NULL").fetchall()
    have = set(page_images(single_page()["raw"])) if rows else set()
    return [r["photo_id"] for r in rows if r["media_id"] in have]


# --- Andrew Chew Folio theme (from Nov 2026) ------------------------------------------------------
# The theme lays out a story's photos itself, whatever gallery block the post uses: rows of
# 1, 2, 2, 1, 3 photos over and over (one left over joins the row before, up to 3), each
# captioned "01 / 12" and the date it was taken (his caption first, if any); all the text paragraphs sit above the photos.
# Learnt from his live posts (Nov 2026); used only for the app's local preview.

STORY_ROWS = (1, 2, 2, 1, 3)
SECTIONS = ("Stories", "Archive", "Lab")          # his photo sections, in menu order
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")


def story_rows(n):
    """How many photos go in each row: [1, 2, 2, 1, 3, 1, 2, …]."""
    rows, k, left = [], 0, n
    while left > 0:
        take = min(STORY_ROWS[k % len(STORY_ROWS)], left)
        if left - take == 1 and take < 3:
            take += 1                                   # a single photo left over joins this row (rows hold up to 3)
        rows.append(take)
        left -= take
        k += 1
    return rows


def story_date(times):
    """The date line under a story, as the theme shows it: '20 March 2026', 'May 2023',
    'May – Nov 2023' or '2017 – 2023'. `times` = ISO capture times (None skipped)."""
    from datetime import datetime
    ds = sorted(datetime.fromisoformat(t[:19]) for t in times if t)
    if not ds:
        return ""
    a, b = ds[0], ds[-1]
    if a.date() == b.date():
        return f"{a.day} {MONTHS[a.month - 1]} {a.year}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{MONTHS[a.month - 1]} {a.year}"
    if a.year == b.year:
        return f"{MONTHS[a.month - 1][:3]} – {MONTHS[b.month - 1][:3]} {a.year}"
    return f"{a.year} – {b.year}"
