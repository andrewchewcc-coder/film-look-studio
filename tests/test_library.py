import json
from pathlib import PurePath

import pytest

from filmlook.library import db, pairing, scan, search, sidecars, thumbs


@pytest.fixture(autouse=True)
def isolated_library(tmp_path, monkeypatch):
    """Never let a test touch the real library's thumbnails."""
    monkeypatch.setattr(thumbs, "THUMB_DIR", tmp_path / "thumbs")


def f(i, name, kind, t=None):
    return {"id": i, "rel_path": f"shoot/{name}", "kind": kind, "capture_time": t}


def as_dict(groups):
    return {p: sorted(m) for p, m in groups}


def test_raw_copy_and_exports_are_one_photo():
    files = [
        f(1, "25-02-12-09-32-26.RAF", "raw", "2025-02-12T09:32:26"),
        f(2, "25-02-12-09-32-26-IG.jpg", "jpg", "2025-02-12T09:32:26"),
        f(3, "25-02-12-09-32-26 copy.RAF", "raw", "2025-02-12T09:32:26"),
        f(4, "25-02-12-09-32-26 copy-IG.jpg", "jpg", "2025-02-12T09:32:26"),
        f(5, "graded/25-02-12-09-32-26_fire-dragon-chrome.jpg", "jpg", "2025-02-12T09:32:26"),
    ]
    g = as_dict(pairing.group(files))
    assert g == {1: [(1, "original"), (2, "export"), (3, "copy"), (4, "export"), (5, "export")]}


def test_camera_jpg_is_not_a_grade():
    def soft(i, name, software):
        return {**f(i, name, "jpg", "2025-05-04T18:15:49"), "exif": json.dumps({"software": software})}
    files = [
        f(1, "25-05-04-18-15-49.dng", "raw", "2025-05-04T18:15:49"),
        soft(2, "25-05-04-18-15-49.jpg", "3.1.1"),                     # Leica RAW + JPG mode
        soft(3, "25-05-04-18-15-49-IG.jpg", "ON1 Photo RAW 2025.1"),
        soft(4, "graded/25-05-04-18-15-49_tri-x.jpg", "3.1.1"),         # app export: always a grade
    ]
    g = as_dict(pairing.group(files))
    assert g == {1: [(1, "original"), (2, "camera"), (3, "export"), (4, "export")]}
    fuji = {**f(9, "x.jpg", "jpg"), "exif": json.dumps({"software": "Digital Camera X-T5 Ver4.00"})}
    assert pairing.is_camera_jpg(fuji)
    assert not pairing.is_camera_jpg({**fuji, "exif": json.dumps({"software": "Film Look Studio"})})
    assert not pairing.is_camera_jpg({**fuji, "exif": json.dumps({"software": None})})
    edited = {**soft(5, "x.jpg", "4.0.0")}                             # Camera Raw keeps the firmware tag
    assert not pairing.is_camera_jpg({**edited, "exif": json.dumps(
        {"software": "4.0.0", "modify_time": "2025-05-07T21:12:10"})})
    assert not pairing.is_camera_jpg({**edited, "exif": json.dumps({"software": "4.0.0", "edit_history": True})})
    assert pairing.is_camera_jpg({**edited, "exif": json.dumps(
        {"software": "4.0.0", "modify_time": "2025-05-04T18:15:49", "edit_history": False})})


def test_similar_names_dont_cross_pair():
    files = [
        f(1, "25-10-17-15-55-06-01.dng", "raw"),
        f(2, "25-10-17-15-55-06-011.dng", "raw"),
        f(3, "25-10-17-15-55-06-011-IG.jpg", "jpg"),
    ]
    g = as_dict(pairing.group(files))
    assert g[1] == [(1, "original")]
    assert g[2] == [(2, "original"), (3, "export")]


def test_name_match_rejected_when_capture_times_differ():
    files = [f(1, "A.dng", "raw", "2025-01-01T10:00:00"), f(2, "A-IG.jpg", "jpg", "2025-06-01T10:00:00")]
    assert as_dict(pairing.group(files)) == {1: [(1, "original")], 2: [(2, "original")]}


def test_renamed_export_pairs_by_exact_capture_time():
    files = [f(1, "25-01-01-10-00-00.dng", "raw", "2025-01-01T10:00:00"),
             f(2, "Chinatown final.jpg", "jpg", "2025-01-01T10:00:00")]
    assert as_dict(pairing.group(files)) == {1: [(1, "original"), (2, "export")]}


def test_phone_photos_stand_alone_and_unmatched_onphoto_is_dropped():
    files = [f(1, "20251026_163041.jpg", "jpg", "2025-10-26T16:30:51"),
             f(2, "20251026_163105.jpg", "jpg", "2025-10-26T16:31:05"),
             f(3, "25-12-25-13-52-56 Pano.onphoto", "onphoto")]
    assert as_dict(pairing.group(files)) == {1: [(1, "original")], 2: [(2, "original")]}


def test_sidecars_read_on1_and_xmp(tmp_path):
    on1 = tmp_path / "x.on1"
    on1.write_text(json.dumps({"photos": {"g": {"name": "x.dng", "metadata": {"Rating": 3, "UserFlag": 4}}}}))
    xmp = tmp_path / "y.xmp"
    xmp.write_text('<x xmp:Rating="2" photoshop:SidecarForExtension="raf"/>'
                   '<dc:subject><rdf:Bag><rdf:li>rain</rdf:li></rdf:Bag></dc:subject>')
    before = (on1.stat().st_mtime, xmp.stat().st_mtime)
    assert sidecars.read(on1) == {"target": "x.dng", "rating": 3, "flag": 4, "keywords": []}
    assert sidecars.read(xmp) == {"target": "y.raf", "rating": 2, "flag": None, "keywords": ["rain"]}
    assert (on1.stat().st_mtime, xmp.stat().st_mtime) == before


def test_scan_is_incremental_and_marks_missing(tmp_path, monkeypatch):
    photos = tmp_path / "photos" / "2025 01 01 Test"
    photos.mkdir(parents=True)
    (photos / "A.dng").write_bytes(b"raw-a" * 1000)
    (photos / "A-IG.jpg").write_bytes(b"jpg-a" * 1000)
    (photos / "B.dng").write_bytes(b"raw-b" * 1000)
    (photos / "A.on1").write_text(json.dumps({"photos": {"g": {"name": "A.dng", "metadata": {"Rating": 4}}}}))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")

    first = scan.scan(con)
    assert (first["new"], first["unchanged"]) == (3, 0)
    s = scan.summary(con)
    assert (s["photos"], s["graded"], s["rated"]) == (2, 1, 1)

    again = scan.scan(con)
    assert (again["new"], again["changed"], again["unchanged"]) == (0, 0, 3)

    (photos / "B.dng").unlink()
    scan.scan(con)
    assert con.execute("SELECT missing FROM files WHERE rel_path LIKE '%B.dng'").fetchone()[0] == 1


def test_filters_and_folder_override(tmp_path, monkeypatch):
    from filmlook.library import search
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    shoot = tmp_path / "photos" / "2025 02 12 Wendy"
    shoot.mkdir(parents=True)
    for n in ("A.dng", "B.dng"):
        (shoot / n).write_bytes(n.encode() * 500)
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    con.execute("UPDATE photos SET category='street'")
    con.commit()
    assert search.search(con)["total"] == 2                      # street + travel by default
    assert search.search(con, categories=["portrait"])["total"] == 0
    folder = search.folder_categories(con)[0]
    assert folder["suggested"] == "street" and folder["override"] is None
    search.set_folder_category(con, folder["id"], "portrait")
    assert search.search(con)["total"] == 0                      # hidden from the default view
    assert search.search(con, categories=["portrait"])["total"] == 2
    assert search.search(con, categories=None)["total"] == 2     # "everything"


def test_pause_halfway_then_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    for shoot in ("2025 01 01 A", "2025 01 02 B", "2025 01 03 C"):
        d = tmp_path / "photos" / shoot
        d.mkdir(parents=True)
        (d / "X.dng").write_bytes(shoot.encode() * 400)
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    calls = []

    def stop_after_first_folder():
        calls.append(1)
        return len(calls) > 2
    first = scan.scan(con, should_stop=stop_after_first_folder)
    assert first["stopped"] and 0 < scan.summary(con)["photos"] < 3
    second = scan.scan(con)
    assert not second["stopped"] and scan.summary(con)["photos"] == 3
    assert second["unchanged"] >= 1        # the folder done before pausing isn't re-read


def test_blocked_folders_and_remove_root(tmp_path, monkeypatch):
    import pytest
    from pathlib import Path
    for bad in ("/", str(Path.home()), "/System", "/Volumes"):
        with pytest.raises(ValueError):
            scan.check_folder(bad)
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    d = tmp_path / "photos" / "2025 01 01 A"
    d.mkdir(parents=True)
    (d / "X.dng").write_bytes(b"x" * 999)
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    assert scan.summary(con)["photos"] == 1
    root_id = scan.list_roots(con)[0]["id"]
    assert scan.remove_root(con, root_id) == 1
    assert scan.summary(con)["photos"] == 0 and not scan.list_roots(con)
    assert (d / "X.dng").exists()          # the photo itself is untouched


def test_quality_sharp_vs_blurred_and_verdicts():
    import numpy as np
    from PIL import Image, ImageFilter
    from filmlook.library import quality
    rng = np.random.default_rng(1)
    sharp = Image.fromarray((rng.random((600, 900)) * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(0.4))
    blurred = sharp.filter(ImageFilter.GaussianBlur(4))
    s, b = quality.measure_image(sharp), quality.measure_image(blurred)
    assert s["sharpness"] > 0.5 > b["sharpness"]
    assert quality.verdict(b, cutoff=0.43) in ("blurry", "motion")
    assert quality.verdict(s, cutoff=0.43) == "ok"
    dark = quality.measure_image(Image.new("L", (400, 300), 2))
    assert quality.verdict(dark) == "too_dark"
    cut = quality.blur_cutoffs([("cam", 0.7 + 0.01 * (i % 5)) for i in range(40)] + [("rare", 0.2)])
    assert 0.6 < cut["cam"] < 0.7 and "rare" not in cut and cut[None] == quality.BLUR_FALLBACK


def test_bursts_need_close_time_same_folder_and_similar_look():
    import numpy as np
    from datetime import datetime, timedelta
    from filmlook.library import quality
    t0 = datetime(2025, 1, 1, 12, 0, 0)
    a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
    photos = [(1, 10, t0, a), (2, 10, t0 + timedelta(seconds=1), a), (3, 10, t0 + timedelta(seconds=2), b),
              (4, 10, t0 + timedelta(seconds=30), b), (5, 11, t0 + timedelta(seconds=1), a)]
    g = quality.group_bursts(photos)
    assert g[1] == g[2] == 1          # same scene, 1 s apart
    assert g[3] == 3                  # different look
    assert g[4] == 4                  # too long after
    assert g[5] == 5                  # other folder


def _fake_library(tmp_path, monkeypatch, n=40):
    """A library of n photos in 4 folders with random embeddings and quality rows."""
    import numpy as np
    from filmlook.library import vision
    rng = np.random.default_rng(0)
    dim = 16
    monkeypatch.setattr(vision, "embed_text", lambda texts: (lambda a: a / np.linalg.norm(a, axis=1, keepdims=True))(
        np.random.default_rng(len(texts)).normal(size=(len(texts), dim)).astype(np.float32)))
    con = db.connect(tmp_path / "lib.db")
    con.execute("INSERT INTO drives (id, uuid, name, mount) VALUES (1, 'U', 'Test', '/nonexistent')")
    for f in range(4):
        con.execute("INSERT INTO folders (id, drive_id, rel_path, category) VALUES (?, 1, ?, 'street')", (f + 1, f"shoot{f}"))
    for i in range(1, n + 1):
        fid = (i - 1) % 4 + 1
        con.execute("INSERT INTO files (id, drive_id, folder_id, rel_path, kind, size, mtime) VALUES (?,1,?,?, 'raw', 1, 0)",
                    (i, fid, f"shoot{fid - 1}/{i}.dng"))
        con.execute("""INSERT INTO photos (id, primary_file_id, folder_id, capture_time, graded, thumb, rating)
                       VALUES (?,?,?,?,?,?,?)""", (i, i, fid, f"2025-10-{(i % 20) + 1:02d}T12:00:{i % 60:02d}",
                                                    int(i % 5 == 0), f"{i}.jpg", 3 if i % 7 == 0 else 0))
        v = rng.normal(size=(vision.VIEWS, dim)).astype(np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True)
        con.execute("INSERT INTO embeddings VALUES (?,?,?,?)", (i, vision.MODEL_ID, f"{i}.jpg", v.astype(np.float16).tobytes()))
        con.execute("""INSERT INTO quality (photo_id, source, sharpness, motion, mean_lum, dark_frac, bright_frac,
                       verdict, burst_id) VALUES (?, 'x', 0.7, 0.1, 0.4, 0.0, 0.0, ?, ?)""",
                    (i, "blurry" if i == 3 else "ok", 2 if i in (2, 6) else i))
    con.commit()
    return con


def test_second_look_candidates_and_decisions_persist(tmp_path, monkeypatch):
    from filmlook.library import secondlook
    con = _fake_library(tmp_path, monkeypatch)
    res = secondlook.suggestions(con, "gems", limit=100)
    ids = {r["id"] for r in res["results"]}
    assert not ids & {5, 10, 15, 20}           # graded photos never suggested
    assert 3 not in ids                         # failed the technical check
    assert len(ids & {2, 6}) == 1               # one frame per burst
    assert res["total"] == len(ids)
    first = res["results"][0]["id"]
    secondlook.decide(con, first, "dismiss")
    secondlook.decide(con, res["results"][1]["id"], "keep")
    con.close()
    con2 = db.connect(tmp_path / "lib.db")      # "restart"
    again = {r["id"] for r in secondlook.suggestions(con2, "gems", limit=100)["results"]}
    assert first not in again
    short = secondlook.suggestions(con2, "shortlist")["results"]
    assert [r["id"] for r in short] == [res["results"][1]["id"]] and short[0]["decision"] == "keep"
    secondlook.decide(con2, first, None)        # undo
    assert first in {r["id"] for r in secondlook.suggestions(con2, "gems", limit=100)["results"]}


def test_second_look_period_and_on_this_day(tmp_path, monkeypatch):
    from datetime import date
    from filmlook.library import secondlook
    con = _fake_library(tmp_path, monkeypatch)
    p = secondlook.suggestions(con, "period", folder_id=2, limit=100)["results"]
    assert p and all(r["folder"] == "shoot1" for r in p)
    d = secondlook.suggestions(con, "this_day", today=date(2026, 10, 5), limit=100)
    assert d["results"] and all(r["time"][5:10] == "10-05" for r in d["results"])
    near = secondlook.suggestions(con, "this_day", today=date(2026, 10, 25), limit=100)
    assert "showing" in near["note"] or not near["results"]


def test_folders_ending_in_a_space_open(tmp_path):
    from fastapi.testclient import TestClient
    from filmlook import server
    shoot = tmp_path / "2026 03 20 Fire Dragon Festival "
    shoot.mkdir()
    from PIL import Image
    Image.new("RGB", (40, 30), (90, 60, 30)).save(shoot / "a.jpg")
    r = TestClient(server.app).post("/api/folder", json={"folder": str(shoot)})
    assert r.status_code == 200 and r.json()["photos"] == ["a.jpg"]


def test_library_filters_by_culling_marks_and_stars(tmp_path, monkeypatch):
    from filmlook.library import search
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    d = tmp_path / "photos" / "2025 01 01 A"
    d.mkdir(parents=True)
    for n in ("A.dng", "B.dng", "C.dng"):
        (d / n).write_bytes(n.encode() * 300)
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    con.execute("UPDATE photos SET category='street'")
    ids = [r[0] for r in con.execute("SELECT id FROM photos ORDER BY id")]
    con.execute("INSERT INTO marks (photo_id, flag, rating) VALUES (?, 'pick', 4), (?, 'reject', NULL)", (ids[0], ids[1]))
    con.commit()
    assert search.search(con, flag="pick")["total"] == 1
    assert search.search(con, flag="reject")["total"] == 1
    assert search.search(con, flag="none")["total"] == 1
    assert search.search(con, stars=3)["total"] == 1
    top = search.search(con, flag="pick")["results"][0]
    assert top["mark"] == "pick" and top["my_rating"] == 4


def test_second_look_keep_is_a_pick(tmp_path, monkeypatch):
    from filmlook.library import secondlook
    from tests.test_library import _fake_library
    con = _fake_library(tmp_path, monkeypatch)
    pick = lambda pid: con.execute("SELECT flag FROM marks WHERE photo_id=?", (pid,)).fetchone()
    secondlook.decide(con, 7, "keep")
    assert pick(7)[0] == "pick"
    secondlook.decide(con, 7, None)                  # undo
    assert pick(7)[0] is None
    con.execute("INSERT INTO marks (photo_id, flag) VALUES (9, 'pick')"); con.commit()   # picked in Cull
    short = {r["id"]: r["decision"] for r in secondlook.suggestions(con, "shortlist", limit=50)["results"]}
    assert short.get(9) == "keep"
    secondlook.decide(con, 11, "dismiss")
    assert pick(11) is None or pick(11)[0] is None   # dismiss is not a reject


def test_marks_are_shared_by_cull_library_and_second_look(tmp_path, monkeypatch):
    from filmlook.library import marks, secondlook
    con = _fake_library(tmp_path, monkeypatch)
    short = lambda: {r["id"] for r in secondlook.suggestions(con, "shortlist", limit=50)["results"]}
    gems = lambda: {r["id"] for r in secondlook.suggestions(con, "gems", limit=100)["results"]}
    marks.set_mark(con, 7, flag="pick")                      # picked in Cull
    assert 7 in short()
    marks.set_mark(con, 7, flag=None)                        # unpicked in the Library
    assert 7 not in short() and marks.get(con, 7)["flag"] is None
    secondlook.decide(con, 9, "keep")                        # kept in Second look
    assert marks.get(con, 9)["flag"] == "pick"
    marks.set_mark(con, 9, flag="reject")                    # rejected in the Library
    assert 9 not in short() and 9 not in gems()
    marks.set_mark(con, 11, rating=4)
    assert marks.get(con, 11) == {"flag": None, "rating": 4}
    marks.set_mark(con, 11, rating=0)
    assert marks.get(con, 11)["rating"] is None


def test_pairing_accepts_time_zone_shifted_exports():
    from filmlook.library import pairing
    files = [
        {"id": 1, "rel_path": "s/25-10-28-00-40-49-076.DNG", "kind": "raw", "capture_time": "2025-10-28T00:40:49.118"},
        {"id": 2, "rel_path": "s/25-10-28-00-40-49-076-IG.jpg", "kind": "jpg", "capture_time": "2025-10-28T08:40:49"},
        {"id": 3, "rel_path": "s/25-10-28-00-50-00-077.DNG", "kind": "raw", "capture_time": "2025-10-28T00:50:00"},
        {"id": 4, "rel_path": "s/25-10-28-00-50-00-077-IG.jpg", "kind": "jpg", "capture_time": "2025-10-28T03:07:41"},
    ]
    groups = dict(pairing.group(files))
    assert (2, "export") in groups[1]                    # 8 hours apart: same moment, other zone
    assert 4 in groups and (4, "export") not in groups[3]  # 2h17m apart: not the same photo


def test_browse_reveal_and_forget_deleted(tmp_path, monkeypatch):
    from filmlook.library import browse
    photos = tmp_path / "photos" / "2025 01 01 Test"
    photos.mkdir(parents=True)
    (photos / "A.dng").write_bytes(b"raw-a" * 1000)
    (photos / "A-IG.jpg").write_bytes(b"jpg-a" * 1000)
    (photos / "B.dng").write_bytes(b"raw-b" * 1000)
    (photos / "A.on1").write_text(json.dumps({"photos": {"g": {"name": "A.dng", "metadata": {"Rating": 4}}}}))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    folder = browse.shoots(con)[0]
    assert (folder["photos"], folder["graded"]) == (2, 1)
    items = {p["name"]: p for p in browse.photos(con, folder["id"])}
    paths, offline, exports = browse.reveal_files(con, [items["A.dng"]["id"]])
    assert sorted(PurePath(p).name for p in paths) == ["A.dng", "A.on1"]   # the graded JPG is left out
    assert (offline, exports) == ([], 1)
    assert not any(p["deleted"] for p in items.values())

    from filmlook.library import tags
    tags.add(con, [items["A.dng"]["id"], items["B.dng"]["id"]], ["Sultan Mosque"])   # a tagged photo can be forgotten too
    (photos / "B.dng").unlink()                     # deleted by you in Finder
    scan.scan(con)
    assert [p["name"] for p in browse.photos(con, folder["id"]) if p["deleted"]] == ["B.dng"]
    assert browse.forget_deleted(con, folder["id"]) == 1
    assert [p["name"] for p in browse.photos(con, folder["id"])] == ["A.dng"]
    assert tags.for_photos(con, [items["A.dng"]["id"]])        # the other photo keeps its tag
    assert (photos / "A.dng").exists() and (photos / "A-IG.jpg").exists()


def test_deleted_in_finder_is_noticed_without_a_scan(tmp_path, monkeypatch):
    from filmlook.library import browse
    photos = tmp_path / "photos" / "2025 01 01 Test"
    photos.mkdir(parents=True)
    (photos / "A.dng").write_bytes(b"raw-a" * 1000)
    (photos / "B.dng").write_bytes(b"raw-b" * 1000)
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    folder = browse.shoots(con)[0]
    ids = {p["name"]: p["id"] for p in browse.photos(con, folder["id"])}
    assert browse.recheck(con, ids.values()) == []
    moved = tmp_path / "Bin-B.dng"
    (photos / "B.dng").rename(moved)                  # deleted in Finder (moved to the Bin)
    assert browse.recheck(con, ids.values()) == [ids["B.dng"]]
    assert [p["name"] for p in browse.photos(con, folder["id"]) if p["deleted"]] == ["B.dng"]
    assert browse.deleted_count(con) == 1
    moved.rename(photos / "B.dng")                    # put back from the Bin
    assert browse.forget_selected(con, ids.values()) == []          # both files are there: nothing is removed
    assert browse.deleted_count(con) == 0
    (photos / "A.dng").unlink(); (photos / "B.dng").unlink()
    assert browse.deleted_info(con, photo_ids=[ids["A.dng"]])["count"] == 1
    browse.recheck(con, ids.values())
    assert search.search(con, "", categories=None, deleted=True)["total"] == 2
    assert browse.forget_selected(con, [ids["A.dng"]]) == [ids["A.dng"]]                 # only the one chosen
    assert [p["name"] for p in browse.photos(con, folder["id"])] == ["B.dng"]
    monkeypatch.setattr(browse.drives, "online_mounts", lambda con: {})                  # drive unplugged
    assert browse.forget_selected(con, [ids["B.dng"]]) == []
    monkeypatch.setattr(search.drives, "online_mounts", lambda con: {})
    assert search.search(con, "", categories=None, deleted=True)["total"] == 0


def test_newest_export_is_the_one_shown(tmp_path, monkeypatch):
    import os
    from filmlook.library import browse, essay
    shoot = tmp_path / "photos" / "2025 01 01 Test"
    (shoot / "graded").mkdir(parents=True)
    (shoot / "A.dng").write_bytes(b"raw-a" * 1000)
    def export(name, data, t):
        (shoot / "graded" / name).write_bytes(data)
        os.utime(shoot / "graded" / name, (t, t))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    export("A_look.jpg", b"first" * 2000, 1_700_000_000)
    scan.scan(con)
    a = browse.photos(con, browse.shoots(con)[0]["id"])[0]
    export("A_look-2.jpg", b"second" * 1500, 1_700_000_500)         # re-graded: a little smaller, but newer
    scan.scan(con)
    b = browse.photos(con, browse.shoots(con)[0]["id"])[0]
    assert a["id"] == b["id"] and b["gv"] > a["gv"]                  # new address for the picture
    assert essay.display_source(con, a["id"])[1].name == "A_look-2.jpg"
    assert essay.full_export(con, a["id"]).name == "A_look-2.jpg"
    export("A-IG.jpg", b"ig" * 100, 1_700_000_900)                  # a small web copy is never the 100% / print version
    scan.scan(con)
    assert essay.full_export(con, a["id"]).name == "A_look-2.jpg"


def test_new_shoots_notice(tmp_path, monkeypatch):
    base = tmp_path / "photos"
    shoot = base / "2025 01 01 Test"
    shoot.mkdir(parents=True)
    (shoot / "A.dng").write_bytes(b"raw-a" * 1000)
    (shoot / "A.on1").write_text("{}")
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, base)
    assert [s["name"] for s in scan.new_shoots(con)] == ["2025 01 01 Test"]       # added, not scanned yet
    scan.scan(con)
    assert scan.new_shoots(con) == []                                             # up to date
    (base / "2025 02 02 New").mkdir()
    for n in ("B.dng", "C.dng"):
        (base / "2025 02 02 New" / n).write_bytes(n.encode() * 900)
    (shoot / "D.dng").write_bytes(b"raw-d" * 1000)                                # one more in the old shoot
    found = {s["name"]: s for s in scan.new_shoots(con)}
    assert found["2025 02 02 New"]["new"] and found["2025 02 02 New"]["photos"] == 2
    assert not found["2025 01 01 Test"]["new"] and found["2025 01 01 Test"]["change"] == 1


def test_edited_since_export_is_stale(tmp_path, monkeypatch):
    """Exported, then graded again in the app: flagged (Library filter + badge) until it's exported again."""
    from filmlook.library import search
    photos = tmp_path / "photos" / "2025 01 01 Test"
    photos.mkdir(parents=True)
    (photos / "A.dng").write_bytes(b"raw-a" * 1000)
    (photos / "A-IG.jpg").write_bytes(b"jpg-a" * 1000)
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    raw = con.execute("SELECT drive_id, rel_path, photo_id FROM files WHERE rel_path LIKE '%A.dng'").fetchone()
    exp_t = con.execute("SELECT mtime FROM files WHERE rel_path LIKE '%A-IG.jpg'").fetchone()[0]
    stale = lambda: con.execute(f"SELECT {search._STALE} FROM photos p WHERE p.id=?", (raw[2],)).fetchone()[0]
    assert not stale()                                                 # exported, never graded in the app
    con.execute("INSERT INTO grades (drive_id, rel_path, look, adjust, updated_at) VALUES (?, ?, 'neutral', '{}', datetime(?, 'unixepoch'))",
                (raw[0], raw[1], exp_t - 60))
    assert not stale()                                                 # graded, then exported
    con.execute("UPDATE grades SET updated_at = datetime(?, 'unixepoch')", (exp_t + 600,))
    assert stale()                                                     # graded again after the export


def test_recent_work_lists_what_you_graded_or_exported(tmp_path, monkeypatch):
    """Library → Recently graded / the Recent work shelf: newest work first, older work left out."""
    import time
    from filmlook.library import recent
    photos = tmp_path / "photos" / "2025 01 01 Test"
    photos.mkdir(parents=True)
    for n in "ABC":
        (photos / f"{n}.dng").write_bytes(f"raw-{n}".encode() * 1000)
    (photos / "B-IG.jpg").write_bytes(b"jpg-b" * 1000)
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    now = time.time()
    row = lambda n: con.execute("SELECT drive_id, rel_path, photo_id FROM files WHERE rel_path LIKE ?", (f"%{n}.dng",)).fetchone()
    a, b, c = row("A"), row("B"), row("C")
    con.execute("INSERT INTO grades (drive_id, rel_path, look, adjust, updated_at) VALUES (?, ?, 'neutral', '{}', datetime(?, 'unixepoch'))",
                (a[0], a[1], now - 3600))                                  # graded an hour ago
    con.execute("UPDATE files SET mtime=? WHERE rel_path LIKE '%B-IG.jpg'", (now - 60,))   # exported a minute ago
    con.execute("INSERT INTO edits (drive_id, rel_path, geometry, updated_at) VALUES (?, ?, '{}', datetime(?, 'unixepoch'))",
                (c[0], c[1], now - 20 * 86400))                            # cropped 20 days ago
    r = recent.recent(con, days=7, now=now)
    assert [x["id"] for x in r["results"]] == [b[2], a[2]] and r["total"] == 2
    assert r["results"][0]["worked"] == ["exported"] and r["results"][1]["worked"] == ["graded"]
    assert [x["id"] for x in recent.recent(con, days=30, now=now)["results"]] == [b[2], a[2], c[2]]


def test_tags_find_photos_exactly(tmp_path, monkeypatch):
    from filmlook.library import search, tags
    monkeypatch.setattr(scan.drives, "_volume_info", lambda mount: ("TEST-UUID", "Test"))
    monkeypatch.setattr(scan, "read_exif", lambda paths: {})
    shoot = tmp_path / "photos" / "2025 02 12 Kampong Glam"
    shoot.mkdir(parents=True)
    for n in ("A.dng", "B.dng", "C.dng"):
        (shoot / n).write_bytes(n.encode() * 500)
    con = db.connect(tmp_path / "lib.db")
    scan.add_root(con, tmp_path / "photos")
    scan.scan(con)
    a, b, c = [r[0] for r in con.execute("SELECT p.id FROM photos p JOIN files f ON f.id = p.primary_file_id ORDER BY f.rel_path")]

    assert tags.split(" Sultan  Mosque, rain ,, #rain") == ["Sultan Mosque", "rain"]
    assert tags.add(con, [a, b], "Sultan Mosque, rain") == 4
    assert tags.add(con, [c], ["sultan mosque"]) == 1             # joins the existing spelling
    assert tags.add(con, [a], ["SULTAN MOSQUE"]) == 0             # already there
    assert tags.all_tags(con) == [{"tag": "Sultan Mosque", "count": 3}, {"tag": "rain", "count": 2}]
    assert tags.for_photos(con, [c]) == {c: ["Sultan Mosque"]}

    ids = lambda res: sorted(r["id"] for r in res["results"])
    assert ids(search.search(con, categories=None, tags=["rain"])) == sorted([a, b])
    assert ids(search.search(con, categories=None, tags=["rain", "sultan mosque"])) == sorted([a, b])
    assert ids(search.search(con, categories=None, untagged=True)) == []
    typed = search.search(con, "sultan mosque", categories=None)  # typing the tag = only photos with it
    assert ids(typed) == sorted([a, b, c]) and typed["understood"]["tags"] == ["Sultan Mosque"]
    assert search.search(con, categories=None, tags=["rain"])["results"][0]["tags"] == ["rain", "Sultan Mosque"]

    tags.remove(con, [b], ["rain"])
    assert ids(search.search(con, categories=None, tags=["rain"])) == [a]
    tags.rename(con, "rain", "Sultan Mosque")                     # merging into an existing tag
    assert tags.all_tags(con) == [{"tag": "Sultan Mosque", "count": 3}]
    tags.rename(con, "sultan mosque", "Masjid Sultan")
    assert tags.all_tags(con) == [{"tag": "Masjid Sultan", "count": 3}]
    assert tags.delete(con, "masjid sultan") == 3 and tags.all_tags(con) == []


def test_numbered_same_second_shots_are_separate_photos():
    files = [f(1, "26-11-24-19-30-05.jpg", "jpg", "2026-11-24T19:30:05.100"),
             f(2, "26-11-24-19-30-05-02.jpg", "jpg", "2026-11-24T19:30:05.400"),   # Import's 2nd shot that second
             f(3, "26-11-24-19-30-05-IG.jpg", "jpg", "2026-11-24T19:30:05.100"),   # an export of the first
             f(4, "26-11-24-19-30-09.dng", "raw", "2026-11-24T19:30:09.000"),
             f(5, "26-11-24-19-30-09-02.jpg", "jpg", "2026-11-24T19:30:09.300")]   # JPG-only 2nd shot beside a RAW
    g = as_dict(pairing.group(files))
    assert g == {1: [(1, "original"), (3, "export")], 2: [(2, "original")], 4: [(4, "original")], 5: [(5, "original")]}
