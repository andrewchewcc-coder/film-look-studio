"""Single frame: one photo onto the live Single frames page. Always against tests/fake_wp.py."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fake_wp import PAGE, FakeWP, image  # noqa: E402
from filmlook import publish  # noqa: E402

M = {"id": 2000, "url": "https://x/a.jpg", "thumb": "https://x/a-1024x683.jpg", "alt": 'A "red" <hat>'}


@pytest.fixture
def wp(monkeypatch, tmp_path):
    w = FakeWP()
    monkeypatch.setattr(publish, "load_settings", lambda: {"site": w.url, "user": "andrew"})
    monkeypatch.setattr(publish, "get_password", lambda s=None: "abcd efgh ijkl mnop qrst uvwx")
    monkeypatch.setattr(publish, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(publish, "single_item", lambda con, pid: {
        "photo_id": pid, "stem": "26-12-07-16-27-32", "name": "26-12-07-16-27-32_ektar-100-like", "src": "x", "online": True, "drive": "SSD"})
    monkeypatch.setattr(publish, "single_image", lambda it, edge: None)
    monkeypatch.setattr(publish, "_save_web", lambda im, src, strip, dst: dst.write_bytes(b"jpg"))
    monkeypatch.setattr("time.sleep", lambda s: None)
    yield w
    w.close()


@pytest.mark.parametrize("where,ids", [("end", [42, 50, 43, 2000]), ("start", [2000, 42, 50, 43])])
def test_only_one_block_is_inserted(where, ids):
    new = publish.add_to_gallery(PAGE, M, where)
    assert publish.page_images(new) == ids
    k = next(i for i, (a, b) in enumerate(zip(PAGE, new)) if a != b)          # every old character is still there, in order
    tail = len(PAGE) - k
    extra = new[k:len(new) - tail]
    assert new[:k] + new[len(new) - tail:] == PAGE and extra.count("<!-- wp:image") == 1
    assert 'alt="A &quot;red&quot; &lt;hat&gt;"' in new and new.endswith("</figure>\n<!-- /wp:gallery -->")


def test_other_gallery_shapes():
    empty = '<!-- wp:gallery -->\n<figure class="wp-block-gallery has-nested-images"></figure>\n<!-- /wp:gallery -->'
    assert publish.page_images(publish.add_to_gallery(empty, M)) == [2000]
    caption = PAGE.replace("</figure>\n<!-- /wp:gallery -->", "<figcaption>2023</figcaption></figure>\n<!-- /wp:gallery -->")
    new = publish.add_to_gallery(caption, M)
    assert new.index("wp-image-2000") < new.index("<figcaption>2023")
    with pytest.raises(publish.WPError, match="no Gallery"):
        publish.add_to_gallery(image(1, "loose"), M)
    old = '<!-- wp:gallery {"ids":[1]} -->\n<figure class="wp-block-gallery"><ul><li><img src="a.jpg"/></li></ul></figure>\n<!-- /wp:gallery -->'
    with pytest.raises(publish.WPError, match="older format"):
        publish.add_to_gallery(old, M)


def test_on_page():
    assert publish.on_page(PAGE, "23-04-12-17-31-45-5") and publish.on_page(PAGE, "23-04-05-14-56-56")
    assert not publish.on_page(PAGE, "23-04-05-14-56-5") and not publish.on_page(PAGE, "26-12-07-16-27-32")


def test_upload_adds_the_photo_with_its_caption(wp, tmp_path):
    r = publish.upload_single(None, 7, caption="run rain run", position="end")
    m = wp.media[2000]
    assert m["source_url"].endswith("/26-12-07-16-27-32_ektar-100-like.jpg")    # the theme reads the date from the name
    assert m["caption"] == "run rain run" and m["alt_text"] == "run rain run"
    assert publish.page_images(wp.raw) == [42, 50, 43, 2000] and r["count"] == 4 and r["visible"]
    assert "post=1652" in r["edit"]
    writes = [p for meth, p in wp.calls if meth != "GET"]
    assert writes == ["/wp-json/wp/v2/media", "/wp-json/wp/v2/media/2000", "/wp-json/wp/v2/pages/1652"]   # nothing else touched
    assert next((tmp_path / "website-backups").iterdir()).read_text() == PAGE


def test_a_cached_page_is_reported(wp):
    wp.cached = "the old page"
    assert publish.upload_single(None, 7)["visible"] is False


def test_nothing_is_uploaded_when_it_cannot_be_added(wp, monkeypatch):
    wp.raw = "<!-- wp:paragraph --><p>No gallery</p><!-- /wp:paragraph -->"
    with pytest.raises(publish.WPError):
        publish.upload_single(None, 7)
    wp.raw = PAGE
    wp.reject = True
    with pytest.raises(publish.WPError, match="didn't accept"):
        publish.upload_single(None, 7)
    wp.reject = False
    monkeypatch.setattr(publish, "single_item", lambda con, pid: {"online": False, "drive": "SSD 2", "stem": "a"})
    with pytest.raises(publish.WPError, match="Plug in SSD 2"):
        publish.upload_single(None, 7)
    assert not wp.media and wp.raw == PAGE


def test_cancel_before_the_page_is_changed(wp):
    job = {}
    assert publish.upload_single(None, 7, job=job, cancelled=lambda: True) is None
    assert wp.raw == PAGE


def test_edits_made_meanwhile_are_kept(wp, monkeypatch):
    real = publish.upload_media
    def edit_then_upload(*a, **k):
        wp.raw = PAGE.replace("each stamped", "all stamped")
        return real(*a, **k)
    monkeypatch.setattr(publish, "upload_media", edit_then_upload)
    publish.upload_single(None, 7)
    assert "all stamped" in wp.raw and "wp-image-2000" in wp.raw


def test_a_name_is_never_used_twice(wp):
    """Even after the first one was deleted in WordPress: browsers may still hold the old photo at that address."""
    names = []
    for _ in range(3):
        publish.upload_single(None, 7)
        names.append(Path(wp.media[max(wp.media)]["source_url"]).name)
        wp.raw = PAGE                                                            # taken off the page again
    base = "26-12-07-16-27-32_ektar-100-like"
    assert names == [f"{base}.jpg", f"{base}-2.jpg", f"{base}-3.jpg"]
    assert publish.unique_name("23-04-05-14-56-56-IG", PAGE) == "23-04-05-14-56-56-IG_2"     # on the page already


def test_your_latest_work_is_what_goes_up(tmp_path, monkeypatch):
    """21 Dec 2026: a new grade not exported yet went up as an old 880 px Instagram copy."""
    import os
    from PIL import Image
    from filmlook import edits
    from filmlook.library import db, scan
    shoot = tmp_path / "photos" / "2024 03 21 Test"
    (shoot / "graded").mkdir(parents=True)
    stem = "24-03-21-10-42-22"
    raw, ig = shoot / f"{stem}.RAF", shoot / f"{stem}-IG.jpg"
    Image.new("RGB", (3000, 2000), (90, 90, 90)).save(raw, "JPEG")
    Image.new("RGB", (880, 586), (200, 0, 0)).save(ig)
    os.utime(ig, (1740752304, 1740752304))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr("filmlook.raw.full_size", lambda p: (3000, 2000))
    con = db.connect(tmp_path / "lib.db")
    monkeypatch.setattr(edits, "_con", lambda: con)
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    pid = con.execute("SELECT photo_id FROM files WHERE rel_path LIKE '%.RAF'").fetchone()[0]
    it = publish.single_item(con, pid)
    assert (it["kind"], it["size"], it["small"], it["name"]) == ("graded", [880, 586], True, f"{stem}-IG")   # nothing newer: said to be small

    edits.put_grade(raw, "ektar-100", {"strength": 1, "exposure": 0.2})
    it = publish.single_item(con, pid)
    assert it["kind"] == "raw" and it["newer"] and it["src"] == str(raw) and not it["small"] and not it["stale"]
    assert it["name"].startswith(stem + "_") and it["size"] == [3000, 2000]

    new = shoot / "graded" / f"{stem}_ektar-100-like.jpg"                        # exported: that file now, under its own name
    Image.fromarray(__import__("numpy").random.default_rng(1).integers(0, 255, (1800, 2700, 3), "uint8")).save(new)
    os.utime(new, (4e9, 4e9))
    scan.scan(con)
    it = publish.single_item(con, pid)
    assert (it["kind"], it["src"], it["name"], it["size"]) == ("graded", str(new), f"{stem}_ektar-100-like", [2700, 1800])
    assert publish.single_image(it, 2048).size == (2048, 1365)
    ig.unlink(); new.unlink(); raw.unlink()
    assert publish.single_item(con, pid)["online"] is False


def test_library_search_by_number(tmp_path, monkeypatch):
    from filmlook.library import db, scan, search
    f = search.file_name_in
    assert f("24-03-21-10-42-22") == f(" https://x.com/uploads/2026/12/24-03-21-10-42-22_ektar-100-like-2-1024x683.jpg ") == "24-03-21-10-42-22"
    assert f("DSCF1234.RAF") == f("DSCF1234") == "DSCF1234" and f("tokyo-wait-scaled.jpg") == "tokyo-wait"
    assert not any(map(f, ["rain at night", "red umbrella", "2025", "black and white", "Chinatown", "may 2025", "2025-03-21"]))
    shoot = tmp_path / "photos" / "2024 03 21 Test"
    shoot.mkdir(parents=True)
    for n in ("24-03-21-10-42-22.dng", "24-03-21-10-42-22-IG.jpg", "24-03-21-10-42-22-2.dng", "24-03-21-11-00-00.dng", "DSCF1234.dng"):
        (shoot / n).write_bytes(n.encode() * 1000)
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    got = lambda q: [r["name"] for r in search.search(con, q, categories=["street"])["results"]]
    assert got("24-03-21-10-42-22") == ["24-03-21-10-42-22.dng", "24-03-21-10-42-22-2.dng"]      # the exact one first
    assert len(got("24-03-21")) == 3 and got("dscf1234") == ["DSCF1234.dng"]
    assert search.search(con, "24-03-21-10-42-59")["total"] == 0
