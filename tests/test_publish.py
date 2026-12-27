import base64
import io
import json
import urllib.error

import pytest

from filmlook import publish


def test_site_address_is_cleaned_up():
    assert publish.normalise_site("andrewchewcc.com") == "https://andrewchewcc.com"
    assert publish.normalise_site(" http://andrewchewcc.com/wp-admin/ ") == "https://andrewchewcc.com"
    assert publish.normalise_site("https://example.com/blog/wp-json/") == "https://example.com/blog"
    assert publish.normalise_site("") == ""


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_signs_in_with_the_application_password(monkeypatch):
    seen = {}
    def fake_urlopen(req, timeout=0):
        seen["url"], seen["auth"] = req.full_url, req.headers["Authorization"]
        if "users/me" in req.full_url:
            return FakeResp(json.dumps({"name": "Andrew", "capabilities": {"upload_files": True, "edit_posts": True,
                                                                            "publish_posts": True}}).encode())
        return FakeResp(json.dumps([{"id": 7, "name": "Street works", "count": 13}]).encode())
    monkeypatch.setattr(publish.urllib.request, "urlopen", fake_urlopen)
    s = {"site": "https://example.com", "user": "andrew"}
    r = publish.test_connection(s, password="abcd EFGH 1234")
    assert r["name"] == "Andrew" and r["can_upload"] and r["categories"][0]["name"] == "Street works"
    assert seen["auth"] == "Basic " + base64.b64encode(b"andrew:abcdEFGH1234").decode()   # spaces removed
    assert seen["url"].startswith("https://example.com/wp-json/wp/v2/categories")


def test_wrong_password_gives_a_plain_message(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(json.dumps({"code": "incorrect_password", "message": "x"}).encode()))
    monkeypatch.setattr(publish.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(publish.WPError, match="didn't accept"):
        publish.test_connection({"site": "https://example.com", "user": "a"}, password="nope")


def test_post_content_matches_existing_essays():
    import re
    media = [{"id": 11, "url": "https://x/a.jpg", "thumb": "https://x/a-1024.jpg", "title": "Lamp"},
             {"id": 12, "url": "https://x/b.jpg", "thumb": None, "title": "Door"}]
    html = publish.post_content("First para.\n\nSecond <para>.", media, "The end.", captions=False, style="slideshow")
    assert html.count("<!-- wp:paragraph -->") == 3 and "Second &lt;para&gt;." in html
    vp = json.loads(re.search(r"<!-- wp:visual-portfolio/block (\{.*?\}) /-->", html).group(1))
    assert vp["layout"] == "slider" and vp["slider_effect"] == "fade" and vp["slider_thumbnails"] is True
    assert vp["images_titles_source"] == "none"
    assert [i["id"] for i in vp["images"]] == [11, 12] and vp["images"][1]["imgThumbnailUrl"] == "https://x/b.jpg"
    c = json.loads(re.search(r"<!-- wp:uagb/container (\{.*?\}) -->", html).group(1))
    assert c["widthDesktop"] == 89 and f"uagb-block-{c['block_id']}" in html          # as "A Morning Walk at Bedok Jetty"
    assert json.loads(re.search(r"<!-- wp:visual-portfolio/block (\{.*?\}) /-->",
                                publish.post_content("", media, captions=True, style="slideshow")).group(1))["images_titles_source"] == "title"


def test_carousel_matches_fire_dragon_post():
    import re
    media = [{"id": 11, "url": "https://x/a.jpg", "thumb": None, "title": "Lamp", "alt": "Essay, photo 1",
              "link": "https://x/a/", "sizes": {"full": {"url": "https://x/a.jpg", "width": 2048, "height": 1363}}},
             {"id": 12, "url": "https://x/b.jpg", "thumb": None, "title": "Door"}]
    html = publish.post_content("Intro.", media, "The end.", captions=False)        # carousel is the default
    g = json.loads(re.search(r"<!-- wp:uagb/image-gallery (\{.*?\}) /-->", html).group(1))
    assert g["feedLayout"] == "carousel" and g["columnsDesk"] == 1 and g["imageClickEvent"] == "lightbox"
    assert g["mediaIDs"] == [11, 12] and g["mediaGallery"][0]["alt"] == "Essay, photo 1" and not g["imageDisplayCaption"]
    assert html.index("Intro.") < html.index("image-gallery") < html.index("The end.")
    g2 = json.loads(re.search(r"<!-- wp:uagb/image-gallery (\{.*?\}) /-->",
                              publish.post_content("", media, captions=True)).group(1))
    assert g2["imageDisplayCaption"] and g2["mediaGallery"][1]["caption"] == "Door"


def test_upload_creates_a_draft_and_never_edits(monkeypatch, tmp_path):
    from filmlook.library import db, essay_out
    con = db.connect(tmp_path / "lib.db")
    src = {"publish": {"title": "Lisbon", "category": 7, "intro": "Hello.", "cover": 2, "captions": True,
                       "size": 1600, "strip_gps": True, "alt": {"2": "A tram on a steep street at dusk."}}}
    con.execute("INSERT INTO essays (id, name, look, source) VALUES (1, 'Lisbon', 'leica-m9', ?)", (json.dumps(src),))
    con.commit()
    items = [{"pos": 1, "photo_id": 1, "title": "Tram", "stem": "L1", "file": "01_Tram.jpg", "src": "x", "online": True, "drive": "SSD"},
             {"pos": 2, "photo_id": 2, "title": "", "stem": "L2", "file": "02_L2.jpg", "src": "y", "online": True, "drive": "SSD"}]
    monkeypatch.setattr(essay_out, "plan", lambda con, eid: items)
    monkeypatch.setattr(publish, "load_settings", lambda: {"site": "https://example.com", "user": "a"})
    monkeypatch.setattr(publish, "get_password", lambda s=None: "pw")
    monkeypatch.setattr(publish, "prepare_image", lambda con, it, r, edge, strip, dst: (dst.write_bytes(b"jpg"), dst)[1])
    calls = []
    def fake_request(method, path, s=None, password=None, data=None, headers=None, query=None, raw=None):
        calls.append((method, path, data))
        if path == "wp/v2/users/me":
            return {"name": "A", "capabilities": {"upload_files": True, "edit_posts": True}}
        if path == "wp/v2/categories":
            return []
        if path == "wp/v2/media":
            n = len([c for c in calls if c[1] == "wp/v2/media"])
            return {"id": 100 + n, "source_url": f"https://example.com/{n}.jpg", "media_details": {"sizes": {}}}
        if path.startswith("wp/v2/media/"):
            return {}
        if path == "wp/v2/posts":
            return {"id": 555}
        raise AssertionError(path)
    monkeypatch.setattr(publish, "_request", fake_request)
    r = publish.upload_essay(con, 1)
    post = [c for c in calls if c[1] == "wp/v2/posts"][0][2]
    assert post["status"] == "draft" and post["categories"] == [7] and post["featured_media"] == 102   # cover = photo 2
    assert '"id": 101' in post["content"] and '"caption": "Tram"' in post["content"] and "<p>Hello.</p>" in post["content"]
    alts = [d["alt_text"] for m, p, d in calls if p.startswith("wp/v2/media/")]
    assert alts == ["Tram", "A tram on a steep street at dusk."]                     # your title, else Claude's alt text
    assert all(m in ("GET", "POST") for m, _, _ in calls)                              # never PUT/PATCH/DELETE
    assert not any(p.startswith("wp/v2/posts/") or p.startswith("wp/v2/pages") for _, p, _ in calls)  # no existing post touched
    assert r["post_id"] == 555 and "post=555" in r["edit"]
    saved = json.loads(con.execute("SELECT source FROM essays WHERE id=1").fetchone()[0])["publish"]
    assert saved["post_id"] == 555


def test_story_layout_matches_the_folio_theme():
    from filmlook import publish
    assert publish.story_rows(10) == [1, 2, 2, 1, 3, 1]                  # Lines Out
    assert publish.story_rows(12) == [1, 2, 2, 1, 3, 1, 2]               # Fire Dragon Festival
    assert publish.story_rows(13) == [1, 2, 2, 1, 3, 1, 3]               # Thaipusam
    assert publish.story_rows(15) == [1, 2, 2, 1, 3, 1, 2, 3]            # Rain over Tokyo
    assert publish.story_rows(1) == [1] and publish.story_rows(0) == []
    assert publish.story_date(["2026-03-20T20:21:57", "2026-03-20T19:00:42"]) == "20 March 2026"
    assert publish.story_date(["2023-05-02T10:00:00", "2023-05-20T10:00:00"]) == "May 2023"
    assert publish.story_date(["2023-05-02T10:00:00", "2023-11-20T10:00:00", None]) == "May – Nov 2023"
    assert publish.story_date(["2017-05-02T10:00:00", "2023-11-20T10:00:00"]) == "2017 – 2023"
    assert publish.story_date([]) == ""


def test_web_names_carry_the_date_stem_the_theme_reads():
    assert publish.web_name({"file": "02_Looking-at-you.jpg", "stem": "25-08-09-13-15-03"}) == "02_Looking-at-you_25-08-09-13-15-03.jpg"
    assert publish.web_name({"file": "03_I-want.jpg", "stem": "IMG_1234"}) == "03_I-want.jpg"
    assert publish.web_name({"file": "05_24-03-09-12-53-04-2.jpg", "stem": "24-03-09-12-53-04-2"}) == "05_24-03-09-12-53-04-2.jpg"


def test_exiftool_is_found_without_homebrew_on_path(monkeypatch):
    import os
    from filmlook import engine
    monkeypatch.setenv("PATH", "/usr/bin:/bin")                 # what the Mac app gives the server
    want = next((p for p in ("/opt/homebrew/bin/exiftool", "/usr/local/bin/exiftool") if os.path.exists(p)), None)
    assert engine.exiftool_path() == (engine.shutil.which("exiftool") or want)
