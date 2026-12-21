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
        "photo_id": pid, "stem": "26-12-07-16-27-32", "src": "x", "online": True, "drive": "SSD"})
    monkeypatch.setattr(publish, "prepare_image", lambda con, it, r, edge, strip, dst: (dst.write_bytes(b"jpg"), dst)[1])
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
    assert m["source_url"].endswith("/26-12-07-16-27-32.jpg")                   # the theme reads the date from the name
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
