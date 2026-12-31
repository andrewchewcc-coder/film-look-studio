import numpy as np
from PIL import Image, ImageDraw

from filmlook.library import essay


def test_features_see_lines_colour_and_light():
    stripes = Image.new("RGB", (400, 300), (200, 200, 200))
    d = ImageDraw.Draw(stripes)
    for x in range(0, 400, 40):
        d.rectangle((x, 0, x + 18, 300), fill=(30, 30, 30))
    assert essay.features_of(stripes)["lines"] == "vertical"
    red = Image.new("RGB", (400, 300), (120, 120, 120))
    ImageDraw.Draw(red).ellipse((150, 100, 250, 200), fill=(220, 30, 30))
    f = essay.features_of(red)
    assert f["colour"]["accent"]["name"] == "red"
    dark = essay.features_of(Image.new("RGB", (400, 300), (15, 15, 20)))
    assert dark["light"]["mean"] < 0.25 and dark["colour"]["accent"] is None


def test_gesture_labels_from_pose():
    analysis = {"poses": [{"neck": [0.5, 0.3, 1], "nose": [0.5, 0.25, 1], "left_shoulder": [0.45, 0.32, 1],
                           "right_shoulder": [0.55, 0.32, 1], "left_wrist": [0.4, 0.15, 1], "left_ankle": [0.35, 0.9, 1],
                           "right_ankle": [0.65, 0.9, 1], "left_hip": [0.47, 0.55, 1]}]}
    f = essay.features_of(Image.new("RGB", (300, 300), (128, 128, 128)), analysis, {"gesture": 0.6})
    assert set(f["gesture"]["labels"]) == {"raised arm", "stride"}


def _feat(colour=None, lines="vertical", mean=0.5, contrast=0.15, people=1, scale="medium", pose=None, gesture=0.0):
    hues = [0.0] * 12
    acc = None
    if colour:
        hues[0] = 1.2
        acc = {"name": colour, "lab": [0.6, 0.2, 0.1], "share": 0.05, "chroma": 0.2}
    hist = [0.3 if (i in (11, 0)) == (lines == "vertical") else 0.05 for i in range(12)]
    return {"shape": {"hist": hist, "layout": [1, -1] * 32, "vertical": 0.5, "horizontal": 0.1, "diagonal": 0.2, "edges": 0.02},
            "lines": lines, "colour": {"hues": hues, "accent": acc, "palette": [], "weights": [], "colourful": 0.1},
            "accent_on_person": False, "light": {"mean": mean, "contrast": contrast, "shadows": 0.1, "highlights": 0.05},
            "gesture": {"vec": pose, "labels": [], "score": gesture} if pose else None,
            "pace": {"people": people, "scale": scale, "busy": 0.02, "bright": mean}}


def test_pair_rhymes_and_contrasts():
    red_a, red_b = _feat("red"), _feat("red")
    s, why = essay._colour(red_a, red_b)
    assert "red" in why and s > essay._colour(_feat(), _feat())[0]
    s, why = essay._contrast(_feat(people=8, scale="wide"), _feat(people=0, scale="close"))
    assert why in ("crowded ↔ empty", "close ↔ wide")
    s, why = essay._light(_feat(mean=0.2, contrast=0.3), _feat(mean=0.25, contrast=0.3))
    assert "low-key" in why
    pose = [[0.1 * i, 0.05 * i] for i in range(13)]
    s_same, _ = essay._gesture(_feat(pose=pose, gesture=0.6), _feat(pose=pose, gesture=0.6))
    s_diff, _ = essay._gesture(_feat(pose=pose, gesture=0.6), _feat(pose=[[0.3, -0.2]] * 13, gesture=0.6))
    assert s_same > s_diff


def test_pair_marks_saved(tmp_path):
    from filmlook.library import db
    con = db.connect(tmp_path / "lib.db")
    essay.mark_pair(con, 9, 4, "good", "colour")
    assert tuple(con.execute("SELECT a, b, verdict FROM pair_marks").fetchone()) == (4, 9, "good")
    essay.mark_pair(con, 4, 9, "bad")
    assert con.execute("SELECT verdict FROM pair_marks").fetchone()[0] == "bad"
    essay.mark_pair(con, 4, 9, None)
    assert con.execute("SELECT COUNT(*) FROM pair_marks").fetchone()[0] == 0


def test_optimise_keeps_locks_avoids_duplicates_and_improves():
    rng = np.random.default_rng(1)
    n = 12
    T = rng.random((n, n)) * 0.5
    T = (T + T.T) / 2
    T[0, 1] = T[1, 0] = -2.0                       # 0 and 1 are near-identical
    np.fill_diagonal(T, -2.0)
    ids = list(range(100, 100 + n))
    idx = {p: k for k, p in enumerate(ids)}
    pace = [("medium", "quiet", "mid")] * n
    strength = {p: 0.0 for p in ids}
    start = [ids[0], ids[1]] + ids[2:]
    locked = {ids[5]}
    start[5], start[ids.index(ids[5])] = ids[5], start[5]
    before = essay.score_order(start, T, pace, strength, idx)
    out = essay._optimise(start, locked, T, pace, strength, idx, iters=3000)
    assert sorted(out) == sorted(ids) and out[5] == ids[5]
    assert all(abs(out.index(ids[0]) - out.index(ids[1])) > 1 for _ in [0])
    assert essay.score_order(out, T, pace, strength, idx) >= before


def test_pace_reason_describes_the_change():
    a, b = _feat(scale="wide"), _feat(scale="close")
    assert essay._pace_reason(a, b) == "change of pace: wide → close-up"
    a["pace"]["scale_sure"] = False                       # unsure: say something else
    assert "close-up" not in essay._pace_reason(a, b)
    assert essay._short("gesture", _feat(), _feat()) is None      # nothing to claim


def test_export_names_and_folders(tmp_path, monkeypatch):
    from filmlook.library import essay_out
    assert essay_out.file_name(3, 20, "Café / at night?", "L1000123") == "03_Café-at-night.jpg"
    assert essay_out.file_name(7, 120, "", "L1000123") == "007_L1000123.jpg"
    assert essay_out.file_name(1, 5, "???", "x") == "01_untitled.jpg"
    monkeypatch.setattr(essay_out, "OUT_DIR", tmp_path)
    a, b = essay_out.new_folder("Lisbon: streets"), essay_out.new_folder("Lisbon: streets")
    assert a.name == "Lisbon streets" and b.name == "Lisbon streets 2"     # never overwrites


def test_choose_from_a_brief(monkeypatch):
    import numpy as np
    from filmlook.library import essay

    def v(*xs):
        a = np.array(xs, dtype=np.float32); return a / np.linalg.norm(a)
    pool = {   # id: (z, folder, mono, vec)
        1: (2.0, 1, False, v(1, 0, 0, 0)), 2: (1.9, 1, False, v(1, .02, 0, 0)),     # 2 = near-copy of 1
        3: (1.5, 1, False, v(0, 1, 0, 0)), 4: (1.2, 1, False, v(0, 0, 1, 0)),
        5: (1.0, 2, True, v(0, 0, 0, 1)), 6: (0.2, 3, False, v(.5, .5, .5, .5)), 7: (-1.0, 3, True, v(0, .3, 0, 1)),
    }
    info = {i: {"z": z, "fit": 0.0, "mono": m, "folder": f, "shoot": f"shoot {f}", "graded": True,
                "flag": None, "rating": 0, "scale": None, "vec": vec} for i, (z, f, m, vec) in pool.items()}
    monkeypatch.setattr(essay, "_pool_info", lambda con, ids, theme: {i: dict(info[i]) for i in ids})
    r = essay.choose(None, list(pool), {"count": 3})
    got = [x["id"] for x in r["chosen"]]
    assert got[0] == 1 and 2 not in got                          # best first, never its near-copy
    bench = {x["id"]: x for x in r["bench"]}
    assert bench[2]["reason"].startswith("almost the same") and bench[2]["like_no"] == 1
    r = essay.choose(None, list(pool), {"count": 4, "per_shoot": 2})
    from collections import Counter
    assert max(Counter(info[x["id"]]["folder"] for x in r["chosen"]).values()) <= 2
    r = essay.choose(None, list(pool), {"count": 4, "colour": "bw"})
    assert {x["id"] for x in r["chosen"]} == {5, 7} and "Only 2" in r["note"]
    r = essay.choose(None, list(pool), {"count": 2}, keep=[6])
    assert [x["id"] for x in r["chosen"]][0] == 6 and "you locked it" in r["chosen"][0]["reasons"]


def test_let_the_app_decide_how_many(monkeypatch):
    import numpy as np
    from filmlook.library import essay
    rng = np.random.default_rng(1)
    # 40 different photos: 12 strong ones (and fitting the theme), the rest clearly weaker
    info = {}
    for i in range(1, 41):
        vec = rng.normal(size=16).astype(np.float32); vec /= np.linalg.norm(vec)
        strong = i <= 12
        info[i] = {"z": 1.2 if strong else -0.8, "fit": 0.8 if strong else -0.5, "mono": False, "folder": 1,
                   "shoot": "shoot", "graded": True, "flag": None, "rating": 0, "scale": None, "vec": vec}
    monkeypatch.setattr(essay, "_pool_info", lambda con, ids, theme: {i: dict(info[i]) for i in ids})
    r = essay.choose(None, list(info), {"auto": True, "count": 3, "theme": "mosque"})
    assert r["count"] == 12 and {x["id"] for x in r["chosen"]} == set(range(1, 13))   # the typed number is ignored
    assert r["note"].startswith("The app chose 12") and "mosque" in r["note"]
    # never fewer than 8 (here only 3 are strong), never more than 20 (here all 40 are)
    for i in info:
        info[i].update(z=1.2 if i <= 3 else -0.8, fit=0.0)
    assert essay.choose(None, list(info), {"auto": True})["count"] == essay.AUTO_MIN
    for i in info:
        info[i].update(z=1.0, fit=0.0)
    r = essay.choose(None, list(info), {"auto": True})
    assert r["count"] == essay.AUTO_MAX and "type a number" in r["note"]
    # locked photos count towards it and always stay
    for i in info:
        info[i].update(z=1.2 if i <= 12 else -0.8)
    r = essay.choose(None, list(info), {"auto": True}, keep=[30, 31])
    assert {30, 31} <= {x["id"] for x in r["chosen"]} and r["count"] == 14


def test_book_pdf_writer_makes_valid_pages(tmp_path):
    from PIL import Image
    from filmlook.library import essay_book
    p = tmp_path / "book.pdf"
    w = essay_book.PdfWriter(p)
    for colour in ("white", "red", "blue"):
        w.add_page(Image.new("RGB", (300, 400), colour), 8.0, 10.0, trim_in=0.1)
    w.close()
    data = p.read_bytes()
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    assert data.count(b"/Type /Page ") == 3 and b"/Count 3" in data
    assert b"/MediaBox [0 0 576.000 720.000]" in data and b"/TrimBox [7.200 7.200 568.800 712.800]" in data
    xref = int(data.rsplit(b"startxref", 1)[1].split()[0])
    assert data[xref:xref + 4] == b"xref"                           # the index points where it should
    assert set(essay_book.SIZES) == {"a4-portrait", "a4-landscape", "8x10-portrait", "8x10-landscape", "a5-portrait"}


def test_shot_scale_from_people_and_ai():
    face = {"faces": [{"box": [0.4, 0.2, 0.2, 0.25]}]}
    assert essay.shot_scale(face) == ("close", True)
    walker = {"people": [{"box": [0.4, 0.1, 0.2, 0.8], "conf": 0.9}],
              "poses": [{"left_ankle": [0.5, 0.88, 1], "neck": [0.5, 0.2, 1]}]}
    assert essay.shot_scale(walker) == ("full", True)
    cut = {"people": [{"box": [0.3, 0.3, 0.4, 0.7], "conf": 0.9}], "faces": [{"box": [0.45, 0.32, 0.08, 0.08]}]}
    assert essay.shot_scale(cut) == ("medium", True)
    assert essay.shot_scale({}) == ("wide", False)                 # needs the AI to decide
    assert essay.shot_scale({}, {"close": 2.0, "medium": 0.2, "wide": -0.5})[0] == "close"
    assert essay.shot_scale({}, {"close": -0.5, "medium": 1.5, "wide": 0.2})[0] == "medium"
    small = {"people": [{"box": [0.5, 0.6, 0.03, 0.1], "conf": 0.8}]}
    assert essay.shot_scale(small, {"close": -0.5, "medium": 1.5, "wide": 0.2}) == ("wide", True)


def test_book_printing_orders():
    from filmlook.library import essay_book
    cover = {"kind": "cover"}
    body = [{"kind": "photo", "page": n} for n in range(1, 6)]       # 5 photo pages
    kinds = lambda seq: [p["kind"][0] if p["kind"] != "photo" else str(p["page"]) for p in seq]
    assert kinds(essay_book.reading_order([cover] + body, "printer")) == ["c", "1", "2", "3", "4", "5", "b"]
    assert kinds(essay_book.reading_order([cover] + body, "screen")) == ["c", "b", "1", "2", "3", "4", "5", "b"]
    # double-sided: the cover's back is blank so page 1 is a right-hand page
    assert kinds(essay_book.reading_order([cover] + body, "duplex")) == ["c", "b", "1", "2", "3", "4", "5", "b"]
    zine = essay_book.reading_order([cover] + body, "zine-a5")
    assert len(zine) % 4 == 0 and kinds(zine)[:3] == ["c", "b", "1"]
    # booklet order: 8 pages = 2 sheets; outer sheet front = back cover | front cover
    assert essay_book.imposition(8) == [(7, 0), (1, 6), (5, 2), (3, 4)]


def test_slideshow_slides_are_cached_and_follow_regrades(tmp_path, monkeypatch):
    import os
    import sqlite3
    from PIL import Image
    from filmlook.library import essay_book, essay_out
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE essays (id INTEGER PRIMARY KEY, look TEXT)")
    con.execute("INSERT INTO essays VALUES (1, 'neutral')")
    con.execute("CREATE TABLE photos (id INTEGER PRIMARY KEY)")
    con.execute("INSERT INTO photos VALUES (50)")
    jpg = tmp_path / "graded.jpg"
    Image.new("RGB", (300, 200), (90, 60, 30)).save(jpg)
    monkeypatch.setattr(essay_out, "plan", lambda c, eid: [{"photo_id": 7, "online": True, "src": str(jpg), "kind": "graded"},
                                                           {"photo_id": 8, "online": False, "src": None, "kind": "raw"}])
    monkeypatch.setattr(essay_out.drives, "online_mounts", lambda c: {})
    monkeypatch.setattr(essay, "full_export", lambda c, pid, m=None: jpg)
    calls = []
    monkeypatch.setattr(essay_book, "photo_image", lambda c, it, r, edge: calls.append(edge) or Image.open(jpg).convert("RGB"))
    cache = tmp_path / "slides"
    a = essay_out.slide(con, 1, 7, cache)
    assert a.exists() and Image.open(a).size == (300, 200)
    assert essay_out.slide(con, 1, 7, cache) == a and len(calls) == 1          # second time: from the cache
    os.utime(jpg, (1, 1))                                                      # exported again → a new slide
    assert essay_out.slide(con, 1, 7, cache) != a and len(calls) == 2
    assert essay_out.slide(con, 1, 8, cache) is None                           # drive offline
    assert essay_out.slide(con, 1, 99, cache) is None                          # not in the library
    monkeypatch.setattr(essay_out, "plan_photos", lambda c, ps: [{"photo_id": 50, "online": True, "src": str(jpg), "kind": "graded"}])
    assert essay_out.slide(con, 1, 50, cache).exists()                         # on the light table: full size too


def test_pairs_are_saved_kept_together_and_cleaned(tmp_path):
    import sqlite3
    from filmlook.library import db, essay
    assert essay.clean_pairs([1, 2, 3, 4], {1: True, 2: True, 4: True}) == {1: True, 2: False, 3: False, 4: False}
    assert [[i["photo_id"] for i in u] for u in essay.pair_units(
        [{"photo_id": 1, "paired": 1}, {"photo_id": 2, "paired": 0}, {"photo_id": 3, "paired": 0}])] == [[1, 2], [3]]
    its = [{"photo_id": 1, "paired": 1}, {"photo_id": 2, "paired": 0}, {"photo_id": 3, "paired": 0}]
    assert essay.keep_pairs([2, 3, 1], its) == [3, 1, 2]                 # Arrange: the second follows the first
    # a library from before pairs gets the column
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE essay_items (essay_id INTEGER NOT NULL, photo_id INTEGER NOT NULL, pos INTEGER NOT NULL, "
              "locked INTEGER NOT NULL DEFAULT 0, title TEXT, PRIMARY KEY (essay_id, photo_id))")
    c.commit(); c.close()
    con = db.connect(old)
    assert "paired" in {r[1] for r in con.execute("PRAGMA table_info(essay_items)")}
    con.execute("PRAGMA foreign_keys=OFF")
    eid = con.execute("INSERT INTO essays (name) VALUES ('t')").lastrowid
    essay.set_order(con, eid, [1, 2, 3, 4], paired={1: True})
    got = lambda: [(i["photo_id"], i["paired"]) for i in essay.items(con, eid)]
    assert got() == [(1, 1), (2, 0), (3, 0), (4, 0)]
    essay.set_order(con, eid, [3, 1, 2, 4])                             # moved together: still a pair
    assert got() == [(3, 0), (1, 1), (2, 0), (4, 0)]
    essay.set_order(con, eid, [1, 3, 2, 4])                             # split by an order from elsewhere: no longer
    assert got() == [(1, 0), (3, 0), (2, 0), (4, 0)]
    essay.set_order(con, eid, [1, 2, 3], paired={1: True})
    essay.set_order(con, eid, [1, 3])                                   # its partner taken out
    assert got() == [(1, 0), (3, 0)]
    essay.set_order(con, eid, [1, 2, 3], paired={1: True})
    v = essay.save_version(con, eid, "v")
    essay.set_order(con, eid, [1, 2, 3], paired={})
    essay.restore_version(con, eid, v)
    assert got() == [(1, 1), (2, 0), (3, 0)]


def test_a_pair_slide_puts_both_side_by_side(tmp_path):
    from PIL import Image
    from filmlook.library import essay_out
    Image.new("RGB", (300, 200), (255, 0, 0)).save(tmp_path / "a.jpg")
    Image.new("RGB", (200, 300), (0, 0, 255)).save(tmp_path / "b.jpg")
    out = Image.open(essay_out.pair_slide(tmp_path / "a.jpg", tmp_path / "b.jpg", tmp_path, edge=1000))
    assert out.width <= 1000 and out.getpixel((5, out.height // 2))[0] > 200 and out.getpixel((out.width - 5, out.height // 2))[2] > 200


def test_a_small_only_jpg_is_flagged_and_a_web_copy_never_beats_the_full_export():
    import json
    import sqlite3
    con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE files (drive_id, rel_path, kind, role, photo_id, size, mtime, exif, missing DEFAULT 0)")
    ex = lambda w, h: json.dumps({"width": w, "height": h})
    # photo 1: only an Instagram copy (880 px) -> small
    con.execute("INSERT INTO files VALUES (1,'a-IG.jpg','jpg','export',1,400000,10,?,0)", (ex(880, 585),))
    # photo 2: a full export, then a newer small web copy -> the full one is used, not small
    con.execute("INSERT INTO files VALUES (1,'b.jpg','jpg','export',2,9000000,10,?,0)", (ex(6000, 4000),))
    con.execute("INSERT INTO files VALUES (1,'b-IG.jpg','jpg','export',2,500000,20,?,0)", (ex(1080, 720),))
    # photo 3: never exported -> not flagged (the RAW is rendered)
    assert essay.export_row(con, 2)["rel_path"] == "b.jpg"
    assert essay.small_sources(con, [1, 2, 3]) == {1: 880}


def test_table_piles_and_photos_put_on_the_table():
    import sqlite3
    con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row
    con.executescript("""CREATE TABLE photos (id INTEGER PRIMARY KEY);
        CREATE TABLE essays (id INTEGER PRIMARY KEY, name, look, target, source, updated_at);
        CREATE TABLE essay_items (essay_id, photo_id, pos, locked DEFAULT 0, title, paired DEFAULT 0, PRIMARY KEY (essay_id, photo_id));""")
    con.executemany("INSERT INTO photos VALUES (?)", [(i,) for i in range(1, 9)])
    eid = essay.create(con, "T", {"type": "photos", "ids": [1, 2, 3, 4]})
    essay.set_order(con, eid, [1, 2])
    pool = lambda: essay.essay_pool(con, essay._essay_source(con, eid))
    assert essay.put_on_table(con, eid, [2, 3, 5, 6, 5]) == 2 and pool() == [1, 2, 3, 4, 5, 6]     # 2 and 3 were there
    assert essay.put_on_table(con, eid, [5], quick=True) == 0
    assert [i["photo_id"] for i in essay.items(con, eid)] == [1, 2]                                 # the essay is as it was
    essay.set_piles(con, eid, [{"name": " Night ", "ids": [3, 5, 5]}, {"name": "", "ids": [5, 7]}])
    assert essay._essay_source(con, eid)["piles"] == [{"name": "Night", "ids": [3, 5]}, {"name": "Pile", "ids": [7]}]
    assert pool() == [1, 2, 3, 4, 5, 6, 7]                                                          # a pile keeps its photos
    con.execute("DELETE FROM photos WHERE id=7")
    assert pool() == [1, 2, 3, 4, 5, 6]                                                             # gone from the library
    essay.set_piles(con, eid, [])
    assert pool() == [1, 2, 3, 4, 5, 6]
