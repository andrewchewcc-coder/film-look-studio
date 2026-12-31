"""The Publish tab's list: essays and single frames waiting, kept in this library only."""
import json

import pytest

from filmlook import edits, publish
from filmlook.library import db, essay_out


@pytest.fixture
def con(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "library.db")
    con.execute("PRAGMA foreign_keys=OFF")
    con.execute("INSERT INTO drives (id, uuid, name) VALUES (1, 'x', 'Test')")
    con.execute("INSERT INTO folders (id, drive_id, rel_path) VALUES (1, 1, '2026/2026 05 27 Ipoh')")
    for i in range(1, 5):
        con.execute("INSERT INTO photos (id, primary_file_id, folder_id, capture_time) VALUES (?,?,1,?)", (i, i, f"2026-05-27T10:0{i}:00"))
    con.commit()
    monkeypatch.setattr(essay_out, "plan_photos", lambda c, ps: [
        {"photo_id": p, "stem": f"p{p}", "kind": "graded" if p == 1 else "raw", "online": p != 3, "drive": "Test", "src": f"/x/{p}"} for p, _ in ps])
    monkeypatch.setattr(edits, "get_grade", lambda path: {"look": "a"} if str(path) == "/x/2" else None)
    monkeypatch.setattr(publish, "_request", lambda *a, **k: pytest.fail("talked to the website"))
    return con


def new_essay(con, name, source=None):
    return con.execute("INSERT INTO essays (name, source) VALUES (?,?)", (name, json.dumps(source or {}))).lastrowid


def names(con):
    return [e["name"] for e in publish.queue(con)["essays"]]


def test_essays_are_listed_when_sent_or_uploaded(con):
    a, b = new_essay(con, "A"), new_essay(con, "B", {"publish": {"post_id": 9, "uploaded": "2026-12-28T10:00"}, "ids": [1]})
    assert names(con) == ["B"]                                  # an earlier draft is listed without asking
    publish.set_ready(con, a, True)
    assert sorted(names(con)) == ["A", "B"]
    publish.set_ready(con, b, False)
    e = {x["name"]: x for x in publish.queue(con)["essays"]}
    assert e["B"]["ready"] is False                             # taken off; its draft is still known
    publish.set_ready(con, a, None)
    assert names(con) == ["B"]
    assert json.loads(con.execute("SELECT source FROM essays WHERE id=?", (b,)).fetchone()[0])["ids"] == [1]


def test_single_frames_wait_then_go_live(con, monkeypatch):
    assert publish.add_frames(con, [1, 2, 2, 99], {1: "run rain run"}) == 2    # 99 isn't in the library
    assert publish.add_frames(con, [1, 3]) == 1
    f = {x["id"]: x for x in publish.queue(con)["frames"]}
    assert f[1]["caption"] == "run rain run" and f[1]["shoot"] == "2026 05 27 Ipoh" and f[1]["strip_gps"] is True
    assert [f[i]["graded"] for i in (1, 2, 3)] == ["export", "app", None]
    publish.save_frame(con, 2, caption=" hello ", position="start", strip_gps=False)
    f = {x["id"]: x for x in publish.queue(con)["frames"]}
    assert (f[2]["caption"], f[2]["position"], f[2]["strip_gps"], f[2]["live"]) == ("hello", "start", False, None)
    publish.frame_live(con, 2, "hello", "https://x/single-frames/", 77)
    f = {x["id"]: x for x in publish.queue(con)["frames"]}
    assert f[2]["live"] and f[2]["link"].endswith("single-frames/") and not f[1]["live"]
    page = {"raw": '<!-- wp:gallery --><!-- wp:image {"id":77} --><figure><img class="wp-image-77"/></figure><!-- /wp:image --><!-- /wp:gallery -->'}
    monkeypatch.setattr(publish, "single_page", lambda s=None: page)
    assert publish.frames_on_page(con) == [2]
    page["raw"] = page["raw"].replace("77", "78")                # taken off in WordPress
    assert publish.frames_on_page(con) == []
    assert publish.add_frames(con, [2]) == 1                     # again: waiting once more, caption kept
    f = {x["id"]: x for x in publish.queue(con)["frames"]}
    assert f[2]["live"] is None and f[2]["caption"] == "hello"
    publish.remove_frame(con, 2)
    assert [x["id"] for x in publish.queue(con)["frames"]] == [3, 1]


def test_what_became_of_the_drafts_is_only_read(con, monkeypatch):
    a, b = (new_essay(con, n, {"publish": {"post_id": p}}) for n, p in (("A", 5), ("B", 6)))
    new_essay(con, "C")
    seen = []

    def req(method, path, *x, query=None, **k):
        seen.append((method, path, query["include"], query["status"]))
        return [{"id": 5, "status": "publish", "link": "https://x/a", "date": "2026-12-12T10:00:00"}]
    monkeypatch.setattr(publish, "_request", req)
    st = publish.post_states(con)
    assert seen == [("GET", "wp/v2/posts", "5,6", "any")]
    assert st[a]["status"] == "publish" and st[b]["status"] == "gone" and len(st) == 2
