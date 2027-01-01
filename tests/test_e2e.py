"""Click through the app in a real (windowless) browser and fail on any "Not Found", server error or
page error — the kind of bug a person would otherwise meet first.

Runs against a throwaway library (FILMLOOK_LIBRARY in a temp folder) with a few generated photos,
never your real library or drives. Needs Playwright and its browser in .playwright-browsers
(skipped otherwise). Takes about a minute: `FLS_E2E=1 .venv/bin/python -m pytest tests/test_e2e.py -q`.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BROWSERS = ROOT / ".playwright-browsers"
pytestmark = [pytest.mark.skipif(not BROWSERS.exists(), reason="Playwright's browser isn't installed"),
              pytest.mark.skipif(not os.environ.get("FLS_E2E"), reason="slow: run with FLS_E2E=1 (before every upload)")]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SETUP = r"""
import sys
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
from PIL import Image
from filmlook.library import db, essay, index, marks, scan, vision
shoot = Path(sys.argv[1])
shoot.mkdir(parents=True)
rng = np.random.default_rng(1)
t0 = datetime(2025, 5, 4, 18, 15, 0)
for i in range(6):
    a = (rng.random((40, 60, 3)) * 255).astype(np.uint8)
    im = Image.fromarray(a).resize((1200, 800), Image.BICUBIC)
    ex = Image.Exif(); ex[0x9003] = (t0 + timedelta(seconds=3 * i)).strftime("%Y:%m:%d %H:%M:%S")
    ex[0x010F] = "LEICA CAMERA AG"; ex[0x0110] = "LEICA Q3 43"
    im.save(shoot / f"25-05-04-18-15-{i:02d}.jpg", exif=ex, quality=85)
card = shoot.parent.parent / "CARD" / "DCIM" / "100TEST"          # a pretend memory card for Import
card.mkdir(parents=True)
for i in range(3):
    im = Image.fromarray((rng.random((40, 60, 3)) * 255).astype(np.uint8)).resize((900, 600), Image.BICUBIC)
    ex = Image.Exif(); ex[0x9003] = "2025:06:01 10:00:0" + str(i // 2)   # two in the same second
    im.save(card / f"T000{i}.JPG", exif=ex, quality=85)
(shoot.parent.parent / "DEST").mkdir()
con = db.connect()
scan.add_root(con, str(shoot))
scan.scan(con)
index.build_thumbnails(con)
index.build_quality(con)
ids = [r[0] for r in con.execute("SELECT id FROM photos ORDER BY capture_time")]
v = rng.normal(size=(3, 768)); v /= np.linalg.norm(v, axis=1, keepdims=True)
for k, i in enumerate(ids):                          # three alike, two alike, one alone: what Cull groups by
    con.execute("INSERT INTO embeddings (photo_id, model, thumb, vector) SELECT id, ?, thumb, ? FROM photos WHERE id=?",
                (vision.MODEL_ID, np.tile(v[[0, 0, 0, 1, 1, 2][k]], (vision.VIEWS, 1)).astype(np.float16).tobytes(), i))
con.commit()
marks.set_mark(con, ids[0], flag="pick", rating=3)
eid = essay.create(con, "E2E test essay", {"type": "photos", "ids": ids}, target=6)
essay.set_order(con, eid, ids)
folder = con.execute("SELECT folder_id FROM photos LIMIT 1").fetchone()[0]
print(len(ids), eid, folder)
"""


@pytest.fixture                                          # a fresh library per test: one test's import or edits never reach the next
def app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    env = {**os.environ, "FILMLOOK_LIBRARY": str(tmp / "library"), "PLAYWRIGHT_BROWSERS_PATH": str(BROWSERS),
           "FILMLOOK_USER_LOOKS": str(tmp / "looks")}         # a look saved by a test never joins your own
    fake = tmp / "bin" / "security"                       # a pretend Keychain: the real one is never read or changed
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho abcdefghijklmnopqrstuvwx\n")
    fake.chmod(0o755)
    env["PATH"] = f"{fake.parent}:{env['PATH']}"
    (tmp / "volumes").mkdir()                             # a real memory card in this Mac is never looked at
    env["FILMLOOK_VOLUMES"] = str(tmp / "volumes")
    shoot = tmp / "photos" / "2025 05 04 Test shoot"
    out = subprocess.run([sys.executable, "-c", SETUP, str(shoot)], env=env, cwd=ROOT, capture_output=True, text=True,
                         timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    n, eid, folder = map(int, out.stdout.split()[-3:])
    port = _free_port()
    server = subprocess.Popen([sys.executable, "-m", "filmlook.cli", "serve", "--port", str(port), "--no-browser",
                               str(shoot)], env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "/api/ping", timeout=1)
            break
        except OSError:
            time.sleep(0.25)
    yield {"url": url, "photos": n, "essay": eid, "folder": folder, "env": env, "library": tmp / "library",
           "card": str(tmp / "CARD"), "dest": str(tmp / "DEST")}
    server.terminate()
    server.wait(10)


def test_click_through_every_tab(app):
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    bad, errors = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}")
                if "/api/" in r.url and (r.status == 404 or r.status >= 500) else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app["url"])
        page.wait_for_timeout(2500)
        tab = lambda name: page.get_by_role("button", name=name, exact=True).first.click()

        # Getting started: shown on the first open, a step's button goes to its tab, then not again
        assert page.is_visible("#guideBox") and "six steps" in page.inner_text("#guideBox")
        page.locator('#guideBox button[data-go="lib"]').click()
        assert not page.is_visible("#guideBox") and page.is_visible("#libView")
        page.reload(); page.wait_for_timeout(2000)
        assert not page.is_visible("#guideBox")
        page.click("#keysBtn"); page.click("#keysGuide"); assert page.is_visible("#guideBox")
        page.keyboard.press("p")                                      # keys don't reach the tab behind it
        page.keyboard.press("Escape"); assert not page.is_visible("#guideBox")

        # Import: the pretend card into a temp folder, checked copies, then the new shoot in the Library
        page.evaluate(f"""async () => {{ setTab("imp"); await new Promise(r => setTimeout(r, 1000));
            IM.into = {json.dumps(app['dest'])}; imIntoFill(); $("imInto").value = IM.into; $("imShoot").value = "E2E import";
            imChoose({json.dumps(app['card'])}); await new Promise(r => setTimeout(r, 2500));
            if (!$("imGo").textContent.includes("3 photos")) throw new Error("import plan: " + $("imGo").textContent);
            await api("/api/import/thumb?" + q({{ path: {json.dumps(app['card'] + '/DCIM/100TEST/T0000.JPG')} }}));
            $("imGo").click();
            for (let k = 0; k < 120 && $("imDone").hidden; k++) await new Promise(r => setTimeout(r, 500));
            if (!$("imDone").innerText.includes("3 files copied")) throw new Error("import: " + $("imDone").innerText);
            $("imDone").querySelector("[data-lib]").click(); await new Promise(r => setTimeout(r, 3000));
            if (L.total !== 3 || !$("impView").hidden) throw new Error("imported shoot shows " + L.total);
            setTab("imp"); await new Promise(r => setTimeout(r, 2500));                  // the same card again: folded, nothing new
            const old = document.querySelector("#imDays .imDay.old");
            if (!old || old.querySelector(".imCell") || !$("imGo").hidden) throw new Error("already imported day isn't folded");
            old.querySelector("[data-show]").click(); if (document.querySelectorAll("#imDays .imCell.done").length !== 3) throw new Error("Show");
            imClose(); await new Promise(r => setTimeout(r, 800)); if (!$("impView").hidden) throw new Error("Import didn't close"); }}""")

        # Library: the shoot, a search, Worth a second look / On this day
        tab("Library")
        page.wait_for_timeout(1500)
        page.evaluate("""async () => { for (const v of [...$("lbMode").options].map(o => o.value)) {
            $("lbMode").value = v; $("lbMode").dispatchEvent(new Event("change")); await new Promise(r => setTimeout(r, 1200)); } }""")

        # Tags: tag two photos (T), filter by the tag, type it in search, the viewer's tag box, rename, remove
        page.evaluate("""async () => { $("lbMode").value = ""; await runSearch(); lbSelect(0, {}); lbSelect(1, { metaKey: true });
            document.dispatchEvent(new KeyboardEvent("keydown", { key: "t" })); await new Promise(r => setTimeout(r, 800));
            $("tgIn").value = "Sultan Mosque, rain"; $("tgIn").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
            await new Promise(r => setTimeout(r, 1500)); $("tgDone").click();
            $("lbTags").querySelector('[data-t="rain"]').click(); await new Promise(r => setTimeout(r, 1500));
            if (L.total !== 2) throw new Error("tag filter shows " + L.total);
            $("fClear").click(); await new Promise(r => setTimeout(r, 1000));
            $("libq").value = "sultan mosque"; await runSearch();
            if (L.total !== 2 || !$("lbSub").textContent.includes("tagged")) throw new Error("typing a tag: " + $("lbSub").textContent);
            $("libq").value = ""; await runSearch();
            lbOpenViewer(0); $("vTagIn").value = "night"; $("vTagIn").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
            await new Promise(r => setTimeout(r, 1200)); lbCloseViewer();
            await api("/api/tags/rename", esJSON({ old: "night", new: "rain" }));
            for (const t of ["rain", "Sultan Mosque"]) await api("/api/tags/delete", esJSON({ old: t }));
            await tagsLoad(); if (TG.all.length) throw new Error("tags left over"); }""")

        # Cull: start a cull of the test shoot, compare two frames, zoom
        page.evaluate(f"""async () => {{ const r = await (await api("/api/cull/start", esJSON({{ scope: {{ folder_id: {app['folder']},
            categories: [] }}, label: "E2E" }}))).json();
            await cuLoad(r.session); await new Promise(r => setTimeout(r, 2000));
            cuTag(true); await new Promise(r => setTimeout(r, 800)); tagClose();
            await cuZoom(cuGroup().ids[0], 0.5, 0.5); cuZoomClose();
            cuCompare(); await new Promise(r => setTimeout(r, 2500));
            if (!CMP.on || ![...document.querySelectorAll("#cuCmp img")].every(i => i.naturalWidth)) throw new Error("compare"); cuCompareClose(); }}""")

        # Grade: open a photo, click every tool tab, crop screen + auto-straighten, camera-JPG check, masks list
        tab("Grade")
        page.wait_for_timeout(2500)
        page.evaluate("""async () => { if (!S.photos.length) return;
            await select(S.photos[0]); await new Promise(r => setTimeout(r, 2500));
            for (const k of ["adjust", "mixer", "masks", "crop", "look"]) { gradeTab(k); await new Promise(r => setTimeout(r, 400)); }
            await cropEnter(); await new Promise(r => setTimeout(r, 1500));
            $("crAuto").click(); await new Promise(r => setTimeout(r, 2500));
            $("crAutoV").click(); await new Promise(r => setTimeout(r, 3000));
            setPersp(30, -20); await new Promise(r => setTimeout(r, 1500)); cropExit(true);        // Transform, saved
            await new Promise(r => setTimeout(r, 2500));
            await api("/api/render?" + q({ name: S.photos[0], look: S.look, edge: 400, crop: "saved" }));
            await saveEdit(blankEdit());
            await (await api("/api/mask_info?" + q({ name: S.photos[0], kind: "sky" }))).json();
            const c = document.createElement("canvas"); c.width = c.height = 8;     // a painted mask + both gradients render
            c.getContext("2d").fillRect(0, 0, 4, 8);
            const blob = await new Promise(r => c.toBlob(r, "image/png"));
            const id = (await (await api("/api/brush", { method: "POST", headers: { "Content-Type": "image/png" }, body: blob })).json()).id;
            await api("/api/brush/" + id + ".png");
            await api("/api/brush/" + id + ".png?" + q({ name: S.photos[0], g: JSON.stringify({ crop: [0, 0, 0.5, 1] }) }));   // through another crop
            await api("/api/masks/refit", esJSON({ name: S.photos[0], old: { crop: [0.1, 0.1, 0.8, 0.8] },
              masks: [{ kind: "radial", cx: 0.5, cy: 0.5, rx: 0.2, ry: 0.2 }, { kind: "linear" }, { kind: "brush", id }] }));
            await api("/api/mark_file", esJSON({ name: S.photos[0], flag: "pick", rating: 3 }));   // marking from Grade
            await gradeTag(); await new Promise(r => setTimeout(r, 800));                 // tagging from Grade (T)
            $("tgIn").value = "Grade tag"; $("tgDone").click(); await new Promise(r => setTimeout(r, 1500));
            if (!/tag/.test($("gTag").textContent) || !$("gTag").title.includes("Grade tag")) throw new Error("Grade tag label: " + $("gTag").textContent);
            gradeStep(1); gradeBW(); gradeBW();
            tickThumb(S.photos[0], true); tickThumb(S.photos[Math.min(1, S.photos.length - 1)], true, true);   // Shift-click range
            copyExport(); $("grAskYes").click();                                       // give this grade to the ticked + export
            for (let i = 0; i < 60 && !S.photos.filter(n => S.ticked.has(n)).every(n => S.exported.has(n)); i++)
              await new Promise(r => setTimeout(r, 500));
            if (!S.photos.filter(n => S.ticked.has(n)).every(n => S.exported.has(n))) throw new Error("copy + export ticked didn't export");
            tickAll(false);
            // Re-grade + re-export one photo: the Library must show the new picture, not the one it already had
            const pid = (await (await api("/api/photo_id?" + q({ name: S.photos[0] }))).json()).id;
            const libSrc = async () => { setTab("lib"); $("lbWhere").value = ""; $("lbView").value = "graded"; await runSearch();
              const i = L.photos.findIndex(r => r.id === pid); if (i < 0) throw new Error("re-export: photo not listed");
              lbOpenViewer(i); const im = $("brVImgs").querySelector("img"); await im.decode();
              const c = document.createElement("canvas"); c.width = c.height = 8; const g = c.getContext("2d"); g.drawImage(im, 0, 0, 8, 8);
              const px = [...g.getImageData(0, 0, 8, 8).data].reduce((a, b) => a + b, 0); lbCloseViewer(); return px; };
            for (let k = 0; k < 60 && (await (await api("/api/library/state")).json()).job.running; k++) await new Promise(r => setTimeout(r, 500));
            const was = await libSrc(); setTab("grade");
            const r2 = await (await api("/api/export", esJSON({ names: [S.photos[0]], look: S.look, adjust: { ...S.adjust, exposure: -2 }, own: false }))).json();
            for (let k = 0; k < 120 && !(await (await api("/api/jobs/" + r2.job)).json()).finished; k++) await new Promise(r => setTimeout(r, 500));
            await exportsSeen();
            const now = await libSrc(); setTab("grade");
            if (!(now < was * 0.97)) throw new Error(`re-export: the Library still shows the old picture (${was} → ${now})`);
            // Export, change the grade (out of date), then Back to exported version: up to date again, here and in the Library
            await select(S.photos[0]); await new Promise(r => setTimeout(r, 1500));
            S.adjust.contrast = 0.2; S.adjust.whites = 0.1; saveGradeSoon(); saveGradeNow(); await new Promise(r => setTimeout(r, 800));
            await exportNames([S.current]);
            for (let k = 0; k < 120 && S.stale.has(S.current); k++) await new Promise(r => setTimeout(r, 500));
            await exportsSeen();
            S.adjust.contrast = 0; S.adjust.whites = 0; saveGradeSoon(); saveGradeNow(); await new Promise(r => setTimeout(r, 1500));
            if (!S.stale.has(S.current) || !grCanBack()) throw new Error("changed grade not shown as out of date / no Back button");
            await grBack(); await new Promise(r => setTimeout(r, 1500));
            if (S.adjust.contrast !== 0.2 || S.adjust.whites !== 0.1) throw new Error("Back to exported version: " + JSON.stringify(S.adjust));
            if (S.stale.has(S.current) || grCanBack()) throw new Error("still out of date after Back to exported version");
            const back = (await (await api("/api/library/search?" + q({ q: "", cats: "", limit: 200, graded: "stale" }))).json()).results;
            if (back.some(r => r.id === pid)) throw new Error("Library still says edited since export");
            const rec = await (await api("/api/library/recent?days=7")).json();         // Recently graded
            if (!rec.total) throw new Error("recent work is empty after an export");
            setTab("lib"); lbView("recent"); await new Promise(r => setTimeout(r, 1500));
            if (!L.photos.length) throw new Error("Recently graded is empty after an export");
            $("lbMode").value = ""; lbFilterUI();
            await api("/api/dragfile?" + q({ name: S.photos[0] }));                   // the JPG copy used to drag a photo out
            await api("/api/library/dragfile/" + (await (await api("/api/library/search?cats=&limit=1")).json()).results[0].id);
            await api("/api/render?" + q({ name: S.photos[0], look: S.look, edge: 400, adjust: JSON.stringify({ masks: [
              { kind: "brush", id, exposure: 0.5 }, { kind: "linear", exposure: -0.5 }, { kind: "radial", exposure: 0.5 }] }) })); }""")

        # Essays: the test essay and every panel (AI ones only show their buttons; nothing is sent to Claude)
        tab("Essays")
        page.wait_for_timeout(1500)
        page.evaluate(f"""async () => {{ await esLoad({app['essay']}); await new Promise(r => setTimeout(r, 2500));
            for (const p of ["check", "ai", "pairs", "fill", "export", "book", "contact", "publish", "brief"]) {{
                await esPanel(p); await new Promise(r => setTimeout(r, 1500)); }} }}""")
        # Send to Publish: the essay is on the list with its warnings, and its files' settings open on the right.
        page.click("#esExport")
        page.wait_for_selector("#pubView .pvEssay.sel .pvReady span")
        page.click('.pvEssay.sel [data-a="book"]')
        page.wait_for_selector("#pvSide >> text=Make book PDF")
        page.click('.pvEssay.sel [data-a="back"]')
        page.wait_for_selector("#essayView:not([hidden])")
        assert page.is_hidden("#pubView")
        page.wait_for_timeout(1500)
        # ⋯ opens the essay's settings (look, versions, arrange style, brief).
        page.click("#esMoreBtn"); page.get_by_role("menuitem", name="Look and versions").click()
        assert page.is_visible("#esInLook")
        page.keyboard.press("Escape")
        assert page.is_hidden("#esSet")
        # The table: prints in the row, the guide, drag a print up to the table and back down, a title on
        # the print's border (Tab goes to the next), Wall view, Undo / Redo; then the order is put back as it was.
        page.wait_for_function("LT.data && LT.data.essay === ES.id", timeout=120000)
        page.evaluate("esPanelShut(true)")
        assert page.evaluate("document.querySelectorAll('#esBoard .ltPrint').length") == page.evaluate("ES.photos.length")
        assert page.evaluate("$('ltChecks').querySelectorAll('.ltChk').length") > 0
        start = page.evaluate("ES.photos.map(p => p.id)")
        box = page.locator("#esBoard .ltPrint").nth(1).bounding_box()
        tb = page.locator("#ltTable").bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        for k in range(1, 11):
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + k * (tb["y"] + 60 - box["y"]) / 10)
        page.mouse.up()
        assert page.evaluate("ES.photos.map(p => p.id)") == start[:1] + start[2:]
        assert page.evaluate(f"ltTableIds().includes({start[1]})") and page.locator(".ltGhost").count() == 0
        page.wait_for_timeout(500)                                        # the print glides up to the table
        moved = page.locator(f'#ltTable .ltPrint[data-id="{start[1]}"]').bounding_box()
        first = page.locator("#esBoard .ltPrint").nth(0).bounding_box()
        page.mouse.move(moved["x"] + moved["width"] / 2, moved["y"] + moved["height"] / 2)
        page.mouse.down()
        for k in range(1, 11):
            page.mouse.move(moved["x"] + moved["width"] / 2 + k * (first["x"] + 5 - moved["x"] - moved["width"] / 2) / 10,
                            moved["y"] + moved["height"] / 2 + k * (first["y"] + first["height"] / 2 - moved["y"] - moved["height"] / 2) / 10)
        page.mouse.up()
        assert page.evaluate("ES.photos[0].id") == start[1]
        page.locator("#esBoard .ltPrint").nth(0).locator(".ttl").click()
        page.keyboard.type("First light")
        page.keyboard.press("Tab")
        page.keyboard.type("Second")
        page.keyboard.press("Enter")
        page.evaluate("esSaveNow()")
        saved = page.evaluate(f"async () => (await (await api('/api/essays/{app['essay']}')).json()).photos.map(p => [p.id, p.title])")
        assert saved[0] == [start[1], "First light"] and saved[1][1] == "Second", saved[:2]
        page.click('#esTop [data-view="wall"]')
        assert page.evaluate("$('esBoard').className") == "ltWall"
        page.evaluate("""async () => { while (ES.undo.length) esUndo(); esRedo(); esUndo(); await esSaveNow(); }""")
        assert page.evaluate("ES.photos.map(p => p.id)") == start
        page.click('#esTop [data-view="table"]')
        # Pairs: drop print 3 on the right edge of print 1 → clipped together (saved); the book puts them on facing
        # pages (a blank page 1 first), the slideshow gets one side-by-side slide; the right-click menu; Undo unclips.
        page.wait_for_timeout(500)                                        # prints glide into the row first
        third = page.locator("#esBoard .ltPrint").nth(2).bounding_box()
        one = page.locator("#esBoard .ltPrint").nth(0).bounding_box()
        page.mouse.move(third["x"] + third["width"] / 2, third["y"] + third["height"] / 2)
        page.mouse.down()
        for k in range(1, 11):
            page.mouse.move(third["x"] + third["width"] / 2 + k * (one["x"] + one["width"] - 8 - third["x"] - third["width"] / 2) / 10,
                            third["y"] + third["height"] / 2 + k * (one["y"] + one["height"] / 2 - third["y"] - third["height"] / 2) / 10)
        page.mouse.up()
        assert page.evaluate("ES.photos.slice(0, 2).map(p => p.id)") == [start[0], start[2]]
        assert page.evaluate("ES.photos[0].pairWith") == start[2] and page.locator("#esBoard .ltPair").count() == 1
        page.evaluate("esSaveNow()")
        res = page.evaluate(f"""async () => {{
            const e = await (await api('/api/essays/{app['essay']}')).json();
            const bk = await (await api('/api/essays/{app['essay']}/book_preview', esJSON({{}}))).json();
            const r = await api('/api/essays/{app['essay']}/slide/{start[0]}?pair={start[2]}');
            const im = await createImageBitmap(await r.blob());
            return [e.photos[0].paired, bk.pages.filter(p => p.kind === 'photo')[0].page, r.status, im.width > im.height * 1.6]; }}""")
        assert res == [True, 2, 200, True], res
        page.locator("#esBoard .ltPrint").nth(1).click(button="right")
        page.wait_for_selector("#ltMenu >> text=Unclip the pair")
        page.keyboard.press("Escape")
        page.evaluate("async () => { esUndo(); await esSaveNow(); }")
        assert page.evaluate("ES.photos.map(p => p.id)") == start and page.locator("#esBoard .ltPair").count() == 0
        # Brief: "Let the app decide" greys out the number (both forms)
        auto = page.evaluate("""async () => { await esPanel("brief"); await new Promise(r => setTimeout(r, 800));
            const box = $("ebAuto"); box.checked = true; box.onchange();
            $("brAuto").checked = true; $("brAuto").onchange();
            return [$("ebCount").disabled, $("brCount").disabled].join(" "); }""")
        assert auto == "true true", auto
        page.evaluate("""() => { $("brAuto").checked = false; $("brAuto").onchange(); }""")
        # Pairs → Side by side: the two land on facing pages and show in Spreads view, outlined in green.
        # The test essay may have no suggested pairs: then the button's own steps run for photos 1 and 4.
        sbs = page.evaluate("""async () => { await esPanel("pairs"); await new Promise(r => setTimeout(r, 2000));
            let a = ES.photos[0].id, b = ES.photos[3].id;
            const btn = document.querySelector("#esPanelBody .esPair .sbs");
            if (btn) { const n = btn.closest(".esPair").querySelector(".pnum"); a = +n.dataset.a; b = +n.dataset.b; btn.click(); }
            else if (esSideBySide(a, b)) esFlash([a, b], "spreads");
            await new Promise(r => setTimeout(r, 300));
            const pa = ES.photos.findIndex(p => p.id === a) + 1, pb = ES.photos.findIndex(p => p.id === b) + 1;
            const facing = Math.abs(pa - pb) === 1 && Math.min(pa, pb) % 2 === 0;
            return [ES.view, document.querySelectorAll("#esBoard .ltPrint.flash").length, facing].join(" "); }""")
        assert sbs == "spreads 2 true", sbs
        page.evaluate("""async () => { await api("/api/tags/delete", esJSON({ old: "Grade tag" })); }""")      # tagged from Grade above
        # Slideshow: title card, then the photos (rendered from the RAW at full-screen size), end card, Esc
        page.click("#esShow")
        page.wait_for_function("SS.on && SS.i === -1 && $('ssStart').classList.contains('on')")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("SS.i === 0 && [...document.querySelectorAll('#ssView .ssImg.on')].some(im => im.naturalWidth > 0)",
                               timeout=60000)
        page.keyboard.press("End")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("$('ssEnd').classList.contains('on') && $('ssN').textContent === 'End'", timeout=60000)
        page.keyboard.press("Escape")
        page.wait_for_function("!SS.on && $('ssView').hidden")

        # ⌘K: go anywhere lists tabs, shoots, essays and culls
        page.evaluate("async () => { await goOpen(); $('goQ').value = 'e2e'; goDraw(); goClose(); }")

        # Settings: every section renders
        page.evaluate("async () => { await openSettings(); await new Promise(r => setTimeout(r, 2500)); $('setClose').click(); }")
        browser.close()
    assert not bad, "Server said Not Found / error for: " + "; ".join(sorted(set(bad))[:10])
    assert not errors, "The page hit a script error: " + "; ".join(errors[:5])


def _site(app, **kw):
    """The pretend website, connected."""
    sys.path.insert(0, str(Path(__file__).parent))
    from fake_wp import FakeWP
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    wp = FakeWP(**kw)
    (app["library"] / "publish.json").write_text(json.dumps({"site": wp.url, "user": "andrew"}))
    return wp


def test_single_frame_from_library_grade_and_essays(app):
    """Put photos in Publish from everywhere, then one by one on the Single frames page of a pretend website
    (tests/fake_wp.py), by clicking. Nothing is sent before the question is answered."""
    from playwright.sync_api import sync_playwright
    wp = _site(app)
    from filmlook.publish import page_images
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (errors.append("browser box: " + d.message), d.dismiss()))
            page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
            page.goto(app["url"])
            page.wait_for_timeout(2000)
            page.get_by_role("button", name="Library", exact=True).first.click()
            page.evaluate("""async () => { $("lbMode").value = ""; $("libq").value = ""; await runSearch(); lbClearSel(); }""")
            assert not page.is_visible("#lbSingle")                       # only with a photo selected
            page.evaluate("""async () => { $("libq").value = "25-05-04-18-15-02"; await runSearch(); }""")     # a photo's number
            assert page.evaluate("L.photos.map(p => p.name).join()") == "25-05-04-18-15-02.jpg"
            assert "1 photo with" in page.inner_text("#lbSub")
            page.evaluate("""async () => { $("libq").value = ""; await runSearch(); }""")
            page.evaluate("lbSelect(0, {})")
            page.click("#lbSingle")
            page.wait_for_selector("#pubView .pvFrame.sel")
            page.fill("#sfCap", "run rain run")
            page.wait_for_selector("#sfFrom >> text=On your website: 25-05-04-18-15-", timeout=60000)
            assert "1200 × 800" in page.inner_text("#sfFrom") and "This picture is small" in page.inner_text("#sfWarn")
            pid = page.evaluate("PV.sel.id")
            page.wait_for_function("PV.q.frames[0].caption === 'run rain run'")
            # not graded: grading comes first, but it can be sent as it is
            assert page.is_visible('.pvFrame.sel [data-a="grade"]') and not page.query_selector('.pvFrame.sel [data-a="live"]')
            page.click("#sfAsIs")
            page.wait_for_selector("#grAsk >> text=Put this photo live?")
            said = page.inner_text("#grAsk")
            assert "run rain run" in said and "Last on your Single frames page" in said and "straight away" in said and "GPS location removed" in said
            page.keyboard.press("Enter")                                  # Return alone never says yes
            page.wait_for_selector("#grAsk", state="hidden")
            page.wait_for_timeout(500)
            assert not wp.media                                           # nothing sent before confirming
            page.click("#sfAsIs")
            page.click("#grAskYes")
            page.wait_for_selector("#pvSide >> text=Added. Single frames now has 4 photos", timeout=60000)
            assert wp.media[2000]["caption"] == "run rain run" and page_images(wp.raw) == [42, 50, 43, 2000]
            assert wp.media[2000]["bytes"][:2] == b"\xff\xd8"
            page.wait_for_selector("#pvMain .doneRow >> text=run rain run")
            assert page.locator(".pvFrame").count() == 0
            # Add a single frame…: choose several in the Library
            page.click("#pvAdd")
            page.wait_for_selector("#lbAddBar >> text=single frames")
            page.evaluate("async () => { await runSearch(); }")
            page.evaluate("lbSelect(1, {}); lbSelect(2, { metaKey: true })")
            page.click("#lbAddGo")
            page.wait_for_selector("#pubView .pvFrame >> nth=1")
            assert "2 single frames waiting" in page.inner_text("#pvSub")
            page.select_option("#sfPos", "start")
            page.click("#sfAsIs")
            page.wait_for_selector("#grAsk >> text=First on your Single frames page")
            page.click("#grAskYes")
            page.wait_for_selector("#pvSide >> text=now has 5 photos", timeout=60000)
            assert page_images(wp.raw) == [2001, 42, 50, 43, 2000]
            # taken off the page in WordPress: no longer listed as live
            wp.raw = wp.raw.replace("wp-image-2000", "wp-image-7").replace('"id":2000', '"id":7')
            page.evaluate("pvLive()")
            page.wait_for_selector("#pvMain .doneRow >> text=run rain run", state="detached")
            # the same photo again (it is still on the page): warned
            page.evaluate("pvShowFrames([PV.q.frames.find(f => f.live && f.id !== %d).id])" % pid)
            page.wait_for_selector("#sfWarn >> text=already on the page", timeout=60000)
            # off the list
            n = page.locator(".pvFrame").count()
            page.click('.pvFrame.sel [data-a="more"]'); page.get_by_role("menuitem", name="Take off this list").click()
            page.wait_for_function(f"document.querySelectorAll('.pvFrame').length === {n - 1}")
            # Grade: ⋯ → Single frame…
            page.get_by_role("button", name="Grade", exact=True).first.click()
            page.wait_for_timeout(2500)
            page.click("#grMore"); page.get_by_role("menuitem", name="Single frame").click()
            page.wait_for_selector("#pubView .pvFrame.sel")
            # WordPress refuses the login: said plainly, and nothing changes
            wp.reject = True
            page.evaluate("PV.info = {}; pvSide()")
            page.wait_for_selector("#sfFrom >> text=didn't accept")
            page.click("#sfSet")
            page.wait_for_selector("#setBox:not([hidden])")
            assert len(wp.media) == 2
            browser.close()
    finally:
        wp.close()
        (app["library"] / "publish.json").unlink()
    assert not errors, errors[:5]


def test_publish_screen(app):
    """An essay through Publish: sent from Essays, details saved, files made, uploaded as a draft, then live."""
    from playwright.sync_api import sync_playwright
    wp = _site(app)
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (errors.append("browser box: " + d.message), d.dismiss()))
            page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
            page.goto(app["url"])
            page.wait_for_timeout(1500)
            page.click("#tabPub")
            page.wait_for_selector("#pvMain >> text=No essay is waiting")
            page.evaluate(f"async () => {{ setTab('essay'); await esLoad({app['essay']}); }}")
            page.evaluate("ES.photos[0].title = 'Very first'; esSave()")     # a title just typed goes along
            page.click("#esExport")
            page.wait_for_selector("#pbTitle")
            n = page.evaluate("PV.photos.length")
            assert page.evaluate("PV.photos[0].title") == "Very first"
            assert f"{n - 1} without a title" in page.inner_text(".pvEssay.sel") and "Not on your website yet" in page.inner_text(".pvEssay.sel")
            page.wait_for_selector(".pvEssay.sel .pvReady >> text=title")
            page.fill("#pbTitle", "Night & rain")
            page.fill("#pbIntro", "A few words.")
            page.click('.pvEssay.sel [data-a="export"]')                   # at once: what was typed is still saved
            page.wait_for_selector("#esExGo")
            page.click("#pvSide .back")
            page.wait_for_selector("#pbTitle")
            assert page.input_value("#pbTitle") == "Night & rain" and page.input_value("#pbIntro") == "A few words."
            # upload: asked first; Cancel sends nothing
            page.click('.pvEssay.sel [data-a="upload"]')
            page.wait_for_selector("#grAsk >> text=Upload “Night & rain” as a draft?")
            page.click("#grAskNo")
            page.wait_for_timeout(400)
            assert not wp.media and not wp.posts
            page.click('.pvEssay.sel [data-a="upload"]')
            page.click("#grAskYes")
            page.wait_for_selector(".pvEssay .pvJob >> text=Draft created", timeout=90000)
            assert len(wp.media) == n and wp.posts[900]["status"] == "draft" and wp.posts[900]["title"] == "Night & rain"
            page.wait_for_selector(".pvEssay .st >> text=Only you can see it")
            page.click('.pvEssay.sel [data-a="upload"]')                   # again: says there is a draft already
            page.wait_for_selector("#grAsk >> text=There is already a draft")
            page.keyboard.press("Escape")
            page.wait_for_selector("#grAsk", state="hidden")
            wp.posts[900]["status"] = "publish"                            # you publish it in WordPress
            page.evaluate("pvLive()")
            page.wait_for_selector("#pvMain .doneRow >> text=Night & rain")
            assert page.locator(".pvEssay").count() == 0 and len(wp.posts) == 1
            page.click('#pvNav [data-k="live"]')
            page.click("#pvMain .doneRow button")                          # Publish again…
            page.wait_for_selector(".pvEssay.sel")
            # website switched off in Settings: files stay, everything about the website goes
            page.evaluate("pubShow(false); PV.sel = null; pvOpen()")
            page.wait_for_selector("#esExGo")
            assert page.is_hidden("#pvAdd") and page.is_hidden('.pvEssay.sel [data-a="upload"]') and page.is_visible('.pvEssay.sel [data-a="book"]')
            assert page.locator("#pvNav button").count() == 2
            browser.close()
    finally:
        wp.close()
        (app["library"] / "publish.json").unlink()
    assert not errors, errors[:5]


def test_single_back_to_a_jpg_from_another_program(app):
    """Back to exported version when the JPG has no recipe beside it: asks, clears everything here, up to date."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        asked = []
        page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
        page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
        page.goto(app["url"])
        page.wait_for_function("S.photos && S.photos.length && S.current && S.edit")
        name = page.evaluate("""async () => {
            setTab("grade"); await select(S.photos[S.photos.length - 1]);
            await exportNames([S.current]);
            for (let k = 0; k < 120 && !S.exported.has(S.current); k++) await new Promise(r => setTimeout(r, 500));
            await exportsSeen(); return S.current; }""")
        sides = [f for f in (app["library"].parent / "photos").rglob("*.recipe.json") if f.name.startswith(Path(name).stem)]
        assert sides
        for f in sides:
            f.unlink()                                    # now it looks like a JPG from ON1
        r = page.evaluate("""async () => {
            S.look = "leica-m9"; S.adjust.contrast = 0.2; saveGradeSoon(); saveGradeNow();
            await saveEdit({ ...S.edit.geometry, angle: 1.5, crop: [0.1, 0.1, 0.7, 0.7] }); await new Promise(r => setTimeout(r, 1000));
            const before = S.stale.has(S.current) && grCanBack();
            $("grMore").click(); $("popMenu").querySelector("button").click();
            let st; for (let k = 0; k < 40; k++) {              // a busy Mac can need more than a moment
                await new Promise(r => setTimeout(r, 500)); st = (await (await api("/api/state")).json()).stale;
                if (!S.stale.has(S.current) && !st.includes(S.current) && S.look === "neutral") break; }
            return { before, stale: S.stale.has(S.current), hidden: !grCanBack(), look: S.look, crop: S.edit.geometry.crop, server: st.includes(S.current) }; }""")
        browser.close()
    assert r["before"] and not r["stale"] and r["hidden"] and not r["server"], r
    assert r["look"] == "neutral" and not r["crop"], r
    assert len(asked) == 1 and "wasn't made in Pyro Lab" in asked[0], asked


def test_library_buttons_mark_the_whole_selection(app):
    """Select a few photos, click ✕ on one of them: every selected photo is rejected (like the X key), then ↺ unmarks them."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
        page.goto(app["url"]); page.wait_for_timeout(2000)
        page.evaluate('setTab("lib")'); page.wait_for_timeout(2500)
        idx = page.evaluate("L.photos.map((r, i) => [i, r]).filter(([i, r]) => !r.mark).slice(0, 3).map(([i]) => i)")
        assert len(idx) == 3, idx
        cells = [page.locator(f'#grid .cell[data-i="{i}"]') for i in idx]
        cells[0].click(); cells[1].click(modifiers=["Meta"]); cells[2].click(modifiers=["Meta"])
        assert page.evaluate("L.sel.size") == 3
        cells[1].hover(); cells[1].locator('.acts button[data-f="reject"]').click(); page.wait_for_timeout(1500)
        marks = page.evaluate(f"{idx}.map(i => L.photos[i].mark)")
        assert marks == ["reject"] * 3, marks
        assert page.evaluate("L.sel.size") == 3 and "Marked 3 photos: rejected" in page.inner_text("#notice")
        page.locator(f'#grid .cell[data-i="{idx[0]}"]').hover()
        page.locator(f'#grid .cell[data-i="{idx[0]}"] .acts button[data-f=""]').click(); page.wait_for_timeout(1500)
        assert page.evaluate(f"{idx}.map(i => L.photos[i].mark)") == [None] * 3
        # a button on a photo outside the selection marks only that photo
        page.evaluate("lbClearSel()")
        page.locator(f'#grid .cell[data-i="{idx[2]}"]').hover()
        page.locator(f'#grid .cell[data-i="{idx[2]}"] .acts button[data-f="reject"]').click(); page.wait_for_timeout(1000)
        assert page.evaluate(f"{idx}.map(i => L.photos[i].mark)") == [None, None, "reject"]
        page.locator(f'#grid .cell[data-i="{idx[2]}"] .acts button[data-f=""]').click(); page.wait_for_timeout(1000)
        browser.close()


def test_open_recipe_from_pyro_proof(app, tmp_path):
    """Hidden until switched on in Settings; then a recipe sets look, sliders, crop and masks, with the masks exactly where
    the recipe has them, whatever crop the photo had before."""
    from playwright.sync_api import sync_playwright
    from filmlook import geometry, recipes
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    mask = {"kind": "radial", "invert": False, "exposure": 0.4, "contrast": 0, "warmth": 0, "saturation": 0,
            "cx": 0.3, "cy": 0.6, "rx": 0.2, "ry": 0.25, "feather": 0.5}
    adjust = {"strength": 0.9, "exposure": 0.25, "masks": [mask]}
    geom = geometry.normalise({"crop": [0.1, 0.2, 0.6, 0.6], "aspect": "free"})
    errors, asked = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if "/api/" in r.url and r.status >= 500 else None)
        page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
        page.goto(app["url"])
        page.wait_for_function("S.photos && S.photos.length > 4")
        page.evaluate("async () => { setTab('grade'); await select(S.photos[4]); }")
        assert not page.is_visible("#grOpen")
        page.click("#setBtn")
        page.check("#setShowRecipe")
        page.click("#setClose")
        assert page.is_visible("#grOpen")
        name = page.evaluate("S.current")
        side = {**recipes.apply_adjust(recipes.load_look("tri-x-gold"), adjust), "geometry": geom,
                "grade": {"look": "tri-x-gold", "adjust": adjust, "photo": name}}
        f = tmp_path / "quiet.recipe.json"
        f.write_text(json.dumps(side))
        # The photo already has another crop and a mask of its own
        page.evaluate("""async () => { S.adjust.masks = [{ kind: "radial", cx: .5, cy: .5, rx: .3, ry: .3, feather: .5, exposure: -.5, contrast: 0, warmth: 0, saturation: 0 }];
            saveGradeSoon(); saveGradeNow(); await saveEdit({ ...S.edit.geometry, crop: [0.3, 0.3, 0.5, 0.5] }); saveGradeNow(); await new Promise(r => setTimeout(r, 500)); }""")
        before = page.evaluate("JSON.stringify(S.adjust.masks)")
        page.set_input_files("#grOpenFile", str(f))
        page.wait_for_function("S.look === 'tri-x-gold'")
        page.wait_for_timeout(1500)                                            # any late save would land by now
        got = page.evaluate("async () => ({ look: S.look, exposure: S.adjust.exposure, m: S.adjust.masks, file: await (await api('/api/edit?' + q({ name: S.current }))).json() })")
        assert len(asked) == 1 and "not the crop" in asked[0] and "made for" not in asked[0]
        assert got["exposure"] == 0.25 and got["file"]["geometry"]["crop"] == geom["crop"]
        for m in (got["m"][0], got["file"]["grade"]["adjust"]["masks"][0]):     # on screen, and as saved
            assert {k: m[k] for k in ("cx", "cy", "rx", "ry", "exposure")} == {k: mask[k] for k in ("cx", "cy", "rx", "ry", "exposure")}
        page.evaluate("grUndo()")
        assert page.evaluate("S.look") == "neutral" and page.evaluate("JSON.stringify(S.adjust.masks)") != before   # its own mask, moved to the new crop
        assert page.evaluate("S.adjust.masks[0].exposure") == -0.5
        # Another photo asks first; a file that isn't a recipe only says so
        page.evaluate("async () => { await select(S.photos[5]); }")
        page.set_input_files("#grOpenFile", str(f))
        page.wait_for_function("S.look === 'tri-x-gold'")
        assert name in asked[1] and "may not fit" in asked[1]
        bad = tmp_path / "notes.json"
        bad.write_text("hello")
        page.set_input_files("#grOpenFile", str(bad))
        page.wait_for_function("document.querySelector('#notice').textContent.includes(\"isn't a recipe\")")
        assert len(asked) == 2 and page.evaluate("S.look") == "tri-x-gold"
        page.screenshot(path=str(tmp_path / "grade.png"))
        browser.close()
    assert not errors, errors


def test_back_to_exported_keeps_masks_in_place_after_a_crop_change(app):
    """The JPG's masks belong to the JPG's crop: going back must not move them along with the crop."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app["url"])
        page.wait_for_function("S.photos && S.photos.length > 3")
        r = page.evaluate("""async () => {
            const w = ms => new Promise(r => setTimeout(r, ms)), pts = () => { const m = S.adjust.masks; return [m[0].cx, m[0].cy, m[0].rx, m[0].ry, m[1].x0, m[1].y0, m[1].x1, m[1].y1]; };
            const base = { contrast: 0, warmth: 0, saturation: 0 }, out = {};
            setTab("grade"); await select(S.photos[3]);
            await saveEdit({ ...S.edit.geometry, crop: [0.1, 0.2, 0.6, 0.6], aspect: "free" });
            S.adjust.masks = [{ kind: "radial", cx: .3, cy: .6, rx: .2, ry: .25, feather: .5, exposure: .4, ...base }, { kind: "linear", x0: .5, y0: .1, x1: .5, y1: .4, exposure: -.3, ...base }];
            saveGradeSoon(); saveGradeNow(); await w(800);
            await exportNames([S.current]);
            for (let k = 0; k < 60 && !S.exported.has(S.current); k++) await w(500);
            await exportsSeen(); out.exported = pts();
            await saveEdit({ ...S.edit.geometry, crop: [0.3, 0, 0.7, 0.7] }); saveGradeNow(); await w(800); out.moved = pts();
            out.offered = grCanBack();
            grBack(); await w(2000); out.back = pts(); out.crop = S.edit.geometry.crop; out.stale = S.stale.has(S.current);
            out.saved = (await (await api("/api/edit?" + q({ name: S.current }))).json()).grade.adjust.masks[0].cx;
            grUndo(); await w(500); out.undone = pts();
            return out; }""")
        browser.close()
    assert not errors, errors
    assert r["offered"] and r["moved"] != r["exported"]
    assert r["back"] == r["exported"] and r["saved"] == 0.3 and r["crop"] == [0.1, 0.2, 0.6, 0.6] and not r["stale"]
    assert r["undone"] != r["exported"]


def test_top_bar(app):
    """The shared top bar: every tab shows which one is open, Go to…, help and settings open, Quit sits in Settings,
    and a folder outside the Library can still be opened (⌘K and Import)."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1180, "height": 720})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app["url"]); page.wait_for_timeout(1500)
        page.evaluate("guideClose()")
        for tab in ("tabImp", "tabLib", "tabGrade", "tabEssay"):
            page.click("#" + tab); page.wait_for_timeout(300)
            assert page.evaluate("[...document.querySelectorAll('header [aria-current=page]')].map(b => b.id)") == [tab]
            assert page.evaluate("document.querySelector('header').scrollWidth <= innerWidth && document.querySelector('header').offsetHeight < 50")
        page.click("#goBtn"); assert page.is_visible("#goBox")
        page.keyboard.type("open a folder"); page.keyboard.press("Enter"); page.wait_for_timeout(600)
        assert page.is_visible("#picker") and "Grade" in page.inner_text("#picker h3")
        page.reload(); page.wait_for_timeout(1500)
        page.click("#tabImp"); page.wait_for_timeout(500); page.click("#imOpen"); page.wait_for_timeout(600)
        assert page.is_visible("#picker")
        page.reload(); page.wait_for_timeout(1500)
        page.click("#setBtn"); page.wait_for_timeout(500)
        assert page.is_visible("#quitBtn") and page.query_selector("header #quitBtn") is None
        browser.close()
    assert not errors, errors


def _settle(page, ms):
    """Wait a moment, then until the page has had no request running for a while (a busy computer takes longer)."""
    page.wait_for_timeout(ms)
    quiet = 0
    for _ in range(300):
        quiet = quiet + 1 if page.evaluate("window._busy") == 0 else 0
        if quiet >= 3:
            return
        page.wait_for_timeout(80)


def _page(p, app, w=1400, h=900, errors=None):
    page = p.chromium.launch().new_page(viewport={"width": w, "height": h})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
    page.add_init_script("""window._busy = 0; const f = window.fetch;
        window.fetch = (...a) => { _busy++; return f(...a).finally(() => { _busy--; }); };""")
    page.goto(app["url"]); _settle(page, 1500)
    page.evaluate(f"setTab('lib'); lbGo('f:{app['folder']}')"); _settle(page, 900)
    return page


def test_cull_inside_the_library(app):
    """Cull a shoot from its own page in the Library: decide with keys, also while zoomed in; undo; move on by itself;
    leave and come back; the finished window; remove the cull by right-click, keeping the picks."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        page = _page(p, app, errors=errors)
        flag = "CU.frames[cuGroup().ids[CU.fi]].flag || ''"
        page.evaluate("async () => { for (const s of (await (await api('/api/cull/state')).json()).sessions) await api('/api/cull/session/' + s.id, { method: 'DELETE' }); await libMark(L.photos, { flag: null, rating: 0 }); await loadLib(); }")
        assert page.inner_text("#lbCull") == "Cull this shoot"
        page.click("#lbCull"); page.wait_for_selector("#cuPanel .seg3", timeout=120000)      # the first time, the app loads its model
        assert page.is_visible("#cullView") and page.evaluate("document.querySelector('header [aria-current=page]').id") == "tabLib"
        assert page.evaluate("CU.groups.map(g => g.ids.length)") == [3, 2, 1]
        assert page.locator("#cuThumbs .cuTh").count() == 3 and page.locator("#cuStrip .cuTile").count() == 3
        page.evaluate("CU.fi = 0; cuShow()")
        page.keyboard.press("p"); _settle(page, 300)                         # pick: on to the next frame, same group
        assert page.evaluate("[CU.gi, CU.fi]") == [0, 1] and page.evaluate("CU.frames[cuGroup().ids[0]].flag") == "pick"
        page.keyboard.press("Meta+z"); _settle(page, 600)                    # undo: back on that frame, unmarked
        assert page.evaluate("[CU.gi, CU.fi]") == [0, 0] and page.evaluate(flag) == ""
        page.keyboard.press("z"); page.wait_for_function("ZM.id && ZM.w > 0")        # zoomed in, the marks still work
        page.keyboard.press("4"); page.keyboard.press("p"); _settle(page, 900)
        assert page.evaluate("[!!ZM.id, CU.fi, ZM.id === cuGroup().ids[1]]") == [True, 1, True]
        assert page.evaluate("[CU.frames[cuGroup().ids[0]].flag, CU.frames[cuGroup().ids[0]].rating]") == ["pick", 4]
        page.keyboard.press("Escape"); assert page.is_hidden("#cuZoom") and page.is_visible("#cullView")
        page.locator("#cuThumbs .cuTh").nth(0).click(modifiers=["Meta"]); page.locator("#cuThumbs .cuTh").nth(2).click(modifiers=["Meta"])
        assert "these two" in page.inner_text("#cuCmpBtn")
        page.keyboard.press("c"); assert page.evaluate("CMP.ids") == page.evaluate("[cuGroup().ids[0], cuGroup().ids[2]]")
        page.click("#cuCmpClose"); assert page.is_hidden("#cuCmp")
        page.keyboard.press("Enter"); _settle(page, 300)
        assert page.evaluate("[CU.gi, CU.groups[0].done]") == [1, True] and "done" in page.locator("#cuStrip .cuTile").nth(0).inner_text()
        page.evaluate("CU.fi = 0; cuShow()"); page.click("#cuAuto"); page.keyboard.press("x"); _settle(page, 600)  # several frames: a reject stays in the group
        assert page.evaluate("CU.gi") == 1
        page.keyboard.press("p"); _settle(page, 700)                         # a pick moves on
        assert page.evaluate("[CU.gi, CU.groups[1].done]") == [2, True]
        # leave halfway: the Library offers to resume; other tabs come back to the cull
        page.click("#tabGrade"); _settle(page, 300); page.click("#tabLib"); _settle(page, 500)
        assert page.is_visible("#cullView")
        page.click("#cuBack"); _settle(page, 1500)
        assert page.is_visible("#libView") and page.inner_text("#lbCull") == "Resume cull (2/3)" and "Cull 67% done" in page.inner_text("#lbTree")
        page.locator("#lbTree [data-resume]").first.click(); page.wait_for_selector("#cuPanel .seg3")
        assert page.evaluate("CU.gi") == 2
        page.keyboard.press("x"); page.wait_for_selector("#cuDone .nums"); _settle(page, 800)   # the last one: finished
        nums = page.evaluate("[...document.querySelectorAll('#cuSummary .nums b')].map(b => +b.textContent)")
        assert nums == [2, 2, 2], nums
        page.locator('#cuSummary [data-see="pick"]').click(); _settle(page, 1200)
        assert page.is_hidden("#cuDone") and page.evaluate("L.photos.map(r => r.mark)") == ["pick", "pick"]
        page.click("#fClear", force=True) if page.is_visible("#fClear") else page.evaluate("$('fClear').click()")
        _settle(page, 900); assert page.inner_text("#lbCull") == "Cull again"
        page.locator("#lbTree .row.rs", has_text="Test shoot").click(button="right"); page.locator("#popMenu button", has_text="Remove its cull").click()
        _settle(page, 1500)
        assert page.inner_text("#lbCull") == "Cull this shoot" and page.evaluate("L.photos.filter(r => r.mark === 'pick').length") == 2
        page.evaluate("$('fFrom').value = '2025-05-04'; $('fFrom').dispatchEvent(new Event('change'))"); _settle(page, 900)
        assert page.inner_text("#lbCull") == "Cull these photos"                    # a range of dates
        page.context.browser.close()
    assert not errors, errors


def test_library_panel_large_photo_and_rejects(app):
    """The right-hand panel marks a selection and Undo takes it back; the large photo zooms with the slider and shows
    both versions; rejected files deleted from the drive are announced, and can be removed from the Library."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        page = _page(p, app, errors=errors)
        page.evaluate("libMark(L.photos, { flag: null, rating: 0 })"); _settle(page, 900)
        page.evaluate("lbSelect(0, {}); lbSelect(2, { shiftKey: true })")
        assert "3 photos selected" in page.inner_text("#lrTop") and page.inner_text("#lbGrade") == "Grade these 3"
        page.click('#lrTop [data-m="pick"]'); _settle(page, 900)
        assert page.evaluate("L.photos.map(r => r.mark || '-').join('')") == "pickpickpick---" and "All picks\n3" in page.inner_text("#lbViews")
        page.keyboard.press("Meta+z"); _settle(page, 900)
        assert page.evaluate("L.photos.every(r => !r.mark)")
        page.fill("#lrTagIn", "Panel tag"); page.press("#lrTagIn", "Enter"); _settle(page, 900)
        assert page.evaluate("L.photos.filter(r => (r.tags || []).includes('Panel tag')).length") == 3
        page.locator('#lrTop [data-tx="Panel tag"]').click(); _settle(page, 700)
        # large: the slider goes from the whole photo to 100%; a click zooms where you click; Esc goes back one step at a time
        page.locator("#grid .cell").nth(1).dblclick(); page.wait_for_function("$('brVImgs').querySelector('img').naturalWidth > 0")
        assert page.evaluate("[L.zoomed, L.sel.size]") == [False, 3]
        page.set_viewport_size({"width": 1000, "height": 600}); _settle(page, 300)
        page.evaluate("$('brVZoom').value = 600; $('brVZoom').oninput()"); _settle(page, 900)
        z = page.evaluate("[L.zoomed, VZ.z]"); assert z[0] and 0.5 < z[1] < 1, z
        page.keyboard.press("Escape"); assert page.is_visible("#brViewer") and not page.evaluate("L.zoomed")
        page.locator("#brVImgs .vPane").click(); _settle(page, 500); assert page.inner_text("#brVPct") == "100%"
        page.keyboard.press("ArrowRight"); _settle(page, 300); assert "Photo 3 of 6" in page.inner_text("#brVName")
        page.keyboard.press("x"); _settle(page, 600); page.keyboard.press("Escape")
        assert page.is_hidden("#brViewer") and page.evaluate("L.photos[2].mark") == "reject"
        page.set_viewport_size({"width": 1400, "height": 900})
        page.evaluate("async () => { await api('/api/library/scan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); }"); _settle(page, 2500)
        # Rejected: select this shoot's, Show in Finder; the file goes (as if deleted there); the Library says so
        page.locator('#lbViews [data-m="rejects"]').click(); _settle(page, 1000)
        assert page.evaluate("L.photos.length") == 1 and page.is_hidden("#lbGrade")
        page.locator("#grid .dayHead button").click(); assert page.inner_text("#lbFinder2") == "Show 1 in Finder"
        path = page.evaluate("L.photos[0].path"); assert "e2e" in path
        moved = Path(path).with_name("moved.away"); Path(path).rename(moved)
        row = '#lbViews [data-m="gone"]'; assert page.locator(row).count() == 0                  # no such view while nothing is gone
        page.evaluate("lbRecheck()"); page.wait_for_selector(row)
        assert page.inner_text(row).split() == ["Deleted", "from", "drive", "1"]
        page.evaluate("lbSelect(0, {})")
        keep = Path(path); moved.rename(keep); page.click("#lrForget"); _settle(page, 800)      # put back: nothing is removed
        assert page.evaluate("[L.photos.length, !!L.photos[0].deleted]") == [1, False] and not page.locator("#lrForget").count()
        assert page.locator(row).count() == 0
        keep.rename(moved); page.evaluate("lbRecheck()"); page.wait_for_selector("#lrForget")
        # the view: only that photo, whatever the filters, from its preview, large too; removed from there
        page.evaluate("lbView('')"); _settle(page, 900); total = page.evaluate("L.total"); assert total > 1
        page.evaluate("$('fStars').value = '5'"); page.click(row); _settle(page, 900)
        assert page.evaluate("[L.photos.length, L.total, L.photos[0].deleted]") == [1, 1, True] and page.is_hidden("#lbGrade")
        page.evaluate("$('fStars').value = '0'"); assert page.inner_text("#lbTitle") == "Deleted from drive"
        page.locator("#grid .cell").first.click(); assert page.inner_text("#lrForget") == "Remove from library…"
        page.evaluate("window.confirm = (m) => { window.asked = m; return false; }"); page.click("#lrForget"); _settle(page, 600)
        assert "E2E test essay" in page.evaluate("asked") and page.evaluate("L.photos.length") == 1       # says which essay it leaves
        page.locator("#grid .cell").first.dblclick(); page.wait_for_function("$('brVImgs').querySelector('img').naturalWidth > 0")
        page.evaluate("window.confirm = () => true"); page.click("#vForget"); _settle(page, 2000)          # the last one: back to all photos
        assert page.is_hidden("#brViewer") and page.evaluate("[L.total, $('lbMode').value]") == [total - 1, ""]
        assert page.locator(row).count() == 0
        # Not culled yet: a card per shoot
        page.locator('#lbViews [data-m="notculled"]').click(); _settle(page, 700)
        assert page.locator("#grid .shCard").count() >= 1
        # Half-finished culls: only the shoots left part-way, and its number is what it shows; Not culled yet shows all again
        page.evaluate("""() => { const a = L.shoots[0]; a.cull = { session: 1, finished: null, groups: 4, done: 1 };
            L.shoots = [a, { ...a, id: 99901, name: 'Not started', cull: null, graded: 0 }, { ...a, id: 99902, name: 'Done', cull: { ...a.cull, finished: 'x' } }]; lbNotCulled(); }""")
        assert page.locator("#grid .shCard").count() == 2
        row = page.locator("#lbTree [data-going]"); assert row.inner_text().split() == ["Half-finished", "culls", "1"]
        row.click(); _settle(page, 300)
        assert page.locator("#grid .shCard").count() == 1 and "Cull 25% done" in page.inner_text("#grid")
        assert page.inner_text("#lbTitle") == "Half-finished culls" and page.locator("#lbViews .on").count() == 0
        page.locator('#lbViews [data-m="notculled"]').click(); _settle(page, 300)
        assert page.locator("#grid .shCard").count() == 2 and page.inner_text("#lbTitle") == "Not culled yet"
        page.context.browser.close()
    assert not errors, errors


def test_grade_screen(app):
    """The Grade screen: Reset all, tone curve buttons, marks, tags with T, zoom, split, strip filter, export menu, saving a look."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if "/api/" in r.url and r.status >= 500 else None)
        page.on("dialog", lambda d: d.accept())
        page.goto(app["url"])
        page.wait_for_function("S.photos && S.photos.length > 5")
        ev = page.evaluate
        ev("async () => { setTab('grade'); await select(S.photos[2]); }")
        page.wait_for_function("S.afterSrc")
        name = ev("S.current")
        server = lambda: ev("async () => (await (await api('/api/edit?' + q({ name: S.current }))).json())")
        listed = lambda: ev("async () => (await (await api('/api/state')).json()).edited.includes(S.current)")

        # Everything on, with a crop: then Reset all takes all of it off but the crop, and one Undo brings it back
        ev("async () => { const g = S.edit.geometry; await saveEdit({ ...g, crop: [0.1, 0.1, 0.8, 0.8], aspect: 'free' }); }")
        page.click('#gTabs [data-t="look"]')
        page.locator("#looks .look").nth(2).click()
        page.click('#gTabs [data-t="adjust"]')
        assert "on" in page.get_attribute('#curveBtns [data-c="linear"]', "class")
        page.click('#curveBtns [data-c="gentle"]')
        assert "on" in page.get_attribute('#curveBtns [data-c="gentle"]', "class") and page.is_hidden("#curveBox")
        page.click("#curveEdit")
        assert page.is_visible("#curve") and page.inner_text("#curveEdit").strip() == "Hide graph"
        page.click("#curveEdit")
        ev("""() => { S.adjust.exposure = 0.5; S.adjust.masks = [{ kind: "linear", x0: .5, y0: .1, x1: .5, y1: .5, exposure: -.4, contrast: 0, warmth: 0, saturation: 0 }];
            mixSet("blue", -0.4); syncSliders(); renderBig(); }""")
        page.wait_for_timeout(1200)
        full = ev("[S.look, JSON.stringify(S.adjust)]")
        assert [ev(f"document.querySelector('#gTabs [data-t={k}] i').hidden") for k in ("look", "adjust", "mixer", "masks", "crop")] == [False] * 5
        assert listed() and page.inner_text("#grExport") == "Export 1 edited…"
        page.click("#reset")
        page.wait_for_timeout(1200)
        assert ev("S.look") == "neutral" and ev("gradeKey() === JSON.stringify(['neutral', defaults()])")
        got = server()
        assert not got["grade"] and [round(x, 3) for x in got["geometry"]["crop"]] == [0.1, 0.1, 0.8, 0.8]
        assert not listed() and "edited" not in ev("document.querySelector('.thumb.active').className") and page.inner_text("#grExport") == "Export…"
        page.keyboard.press("Meta+z")
        page.wait_for_timeout(1200)
        assert ev("[S.look, JSON.stringify(S.adjust)]") == full and listed()

        # Picks and stars here are the Library's; T tags and never ticks
        page.click('#gMarks [data-m="reject"]')
        page.wait_for_function("(S.marks[S.current] || [])[0] === 'reject'")
        page.keyboard.press("p")
        page.wait_for_function("document.querySelector('#gMarks [data-m=pick]').className === 'pk'")
        page.click('#gMarks [data-s="4"]')
        page.wait_for_function("(S.marks[S.current] || [])[1] === 4")
        assert "4★" in page.inner_text(".thumb.active .cap")
        page.keyboard.press("t")
        page.wait_for_selector("#tagBox:not([hidden])")
        page.fill("#tgIn", "from grade")
        page.click("#tgDone")
        page.wait_for_function("$('gTag').textContent === '1 tag'")
        assert ev("S.ticked.size") == 0

        # Zoom: slider from the whole photo to 400%, Fit, 100%
        ev("() => { const s = $('zSlider'); s.value = 1000; s.dispatchEvent(new Event('input')); }")
        assert page.inner_text("#zLabel") == "400%"
        page.click("#z100")
        assert page.inner_text("#zLabel") == ev("Math.round(Math.max(1, fitScale()) * 100) + '%'")   # this small photo fits at just over 100%
        page.click("#splitBtn")                                                # split shows the whole photo
        page.wait_for_selector("#bigSplit:not([hidden])")
        assert ev("GZ.fit") and "on" in page.get_attribute("#zFit", "class")
        page.click("#splitBtn")
        assert page.is_hidden("#bigSplit")
        page.click('#zoomBar [data-s="grey"]')
        assert ev("getComputedStyle($('center')).backgroundColor") == "rgb(119, 119, 119)"

        # Crop tab opens the crop at once; Cancel leaves things as they were
        page.click('#gTabs [data-t="crop"]')
        page.wait_for_function("CR.on && CR.ww > 10")
        assert page.is_hidden("#grExport") and page.is_hidden("#zoomBar")
        page.click("#crCancel")
        assert page.is_visible("#cropBtn") and page.is_visible("#grExport")

        # The strip: ⌘-click ticks, the filter hides, \\ puts it away
        thumbs = page.locator("#thumbs .thumb")
        for i in (3, 4):
            thumbs.nth(i).click(modifiers=["Meta"])
        assert ev("S.current") == name and page.inner_text("#grExport") == "Export 2 ticked…" and page.inner_text("#copyGrade") == "Give to 2 ticked…"
        page.click("#filmBtn")
        page.get_by_role("menuitem", name="Picks (").click()
        assert ev("stripShown().every(n => S.marks[n][0] === 'pick')") and page.inner_text("#filmBtn").strip() == "Picks"
        page.click("#filmBtn")
        page.get_by_role("menuitem", name="All photos").click()
        page.keyboard.press("\\")
        assert page.is_hidden("#thumbs")
        page.click("#filmBtn")
        assert page.is_visible("#thumbs")

        # Give the grade to the ticked ones: it asks; Cancel does nothing
        page.click("#copyGrade")
        page.click("#grAskNo")
        assert ev("S.edited.size") == 1
        page.click("#copyGrade")
        page.click("#grAskYes")
        page.wait_for_function("S.edited.size === 3")

        # A look of your own: masks and crop stay with the photo
        page.click("#save")
        page.keyboard.type("Test chrome p")                                    # keys typed in the box do nothing to the photo
        page.keyboard.press("Enter")
        page.wait_for_function("$('lookname').textContent === 'Test chrome p'")
        assert ev("S.adjust.masks.length") == 1 and ev("S.adjust.exposure") == 0
        page.click('#gTabs [data-t="look"]')
        assert page.locator("#looks2 .look").count() == 1

        # Export from the menu: this photo only
        page.click("#grExport")
        page.get_by_role("menuitem", name="This photo only").click()
        page.wait_for_function("S.exported.has(S.current)", timeout=60000)
        assert ev("[...S.exported].length") >= 1 and page.inner_text(".thumb.active .cap b") == "graded"
        browser.close()
    assert not errors, errors


def _drag(page, src, to, steps=12):
    """Drag from the middle of a box to a point."""
    x, y = src["x"] + src["width"] / 2, src["y"] + src["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    for k in range(1, steps + 1):
        page.mouse.move(x + k * (to[0] - x) / steps, y + k * (to[1] - y) / steps)
    page.mouse.up()
    page.wait_for_timeout(450)


def test_essays_screen(app):
    """Essays: the essay menu, piles on the table, dragging several, the drawer, spreads, notes, keys, Add photos."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    errors = []
    with sync_playwright() as p:
        page = _page(p, app, errors=errors)
        page.on("dialog", lambda d: (errors.append("a browser dialog: " + d.message), d.accept()))
        ev = page.evaluate
        order, table = "ES.photos.map(p => p.id)", "ltTableShown()"
        ev(f"async () => {{ setTab('essay'); await esLoad({app['essay']}); }}")
        page.wait_for_function("LT.data && LT.data.essay === ES.id", timeout=120000)
        ev("async () => { $('esNote').textContent = ''; esNotesShow(false); esView('table'); }")
        page.wait_for_timeout(500)
        # Take two out with the keyboard, so there are prints on the table
        while ev("ltTableIds().length") < 3:
            page.locator("#esBoard .ltPrint").last.locator(".ph").click()
            page.keyboard.press("Delete")
            page.wait_for_timeout(400)
        start, on = ev(order), ev(table)
        assert f"{len(start)} in the essay · {len(on)} on the table" == page.inner_text("#esSub")
        # The table is above the row; no drawer in this view
        assert page.locator("#ltTable").bounding_box()["y"] < page.locator("#esBoard").bounding_box()["y"]
        assert page.is_hidden("#ltDrawBtn")
        # ⌘-click two, New pile takes them and asks for its name
        pr = lambda i: page.locator(f'#ltTable .ltPrint[data-id="{i}"]')
        pr(on[0]).locator(".ph").click()
        pr(on[1]).locator(".ph").click(modifiers=["Meta"])
        assert page.locator("#ltTable .ltPrint.sel").count() == 2
        page.click("#ltNewPile")
        page.keyboard.type("Night")
        page.keyboard.press("Enter")
        assert ev("ES.piles") == [{"name": "Night", "ids": on[:2]}]
        assert page.locator(".ltPile").count() == 2 and "Unsorted" in page.inner_text(".ltPile >> nth=0")
        page.keyboard.press("Escape")
        # Drag a third into the pile, undo, redo
        pile = lambda k: page.locator(f'.ltPile[data-pile="{k}"]')
        b = pile(0).bounding_box()
        _drag(page, pr(on[2]).locator(".ph").bounding_box(), (b["x"] + 40, b["y"] + 50))
        assert on[2] in ev("ES.piles[0].ids") and ev(order) == start
        page.keyboard.press("Meta+z")
        assert on[2] not in ev("ES.piles[0].ids")
        page.click("#esRedo")
        assert on[2] in ev("ES.piles[0].ids")
        # Saved with the essay
        ev("esSaveNow()")
        assert ev(f"async () => (await (await api('/api/essays/{app['essay']}')).json()).piles")[0]["name"] == "Night"
        # Two at once down into the essay, then one back: it returns to its pile
        page.locator(".ltPile .ph1 button").click()
        page.get_by_role("menuitem", name="Select its prints").click()
        assert page.locator("#ltTable .ltPrint.sel").count() == 3
        page.wait_for_timeout(400)
        b = page.locator("#esBoard .ltPrint").first.bounding_box()
        _drag(page, pr(on[0]).locator(".ph").bounding_box(), (b["x"] - 6, b["y"] + 40))
        now = ev(order)
        assert sorted(now[:3]) == sorted(on[:3]) and now[3:] == start, (now, on, start)
        assert ev("LT.data && ltTableIds().length") == len(on) - 3
        page.locator("#esBoard .ltPrint").first.locator(".ph").click()
        page.keyboard.press("Delete")
        page.wait_for_timeout(400)
        assert pile(0).locator(f'.ltPrint[data-id="{now[0]}"]').count() == 1
        # Wall: the table is a drawer below; hide and show it; drag from it into the wall
        page.click('#esTop [data-view="wall"]')
        page.wait_for_timeout(500)
        assert page.locator("#ltTableWrap").bounding_box()["y"] > page.locator("#esBoard").bounding_box()["y"]
        page.click("#ltDrawBtn")
        assert page.is_hidden("#ltTable") and page.is_hidden("#ltNewPile")
        page.click("#ltDrawBtn")
        page.locator("#ltChips button", has_text="Night").click()
        n = ev("ES.photos.length")
        b = page.locator("#esBoard .ltPrint").first.bounding_box()
        _drag(page, page.locator("#ltDraw .ltPrint .ph").first.bounding_box(), (b["x"] - 4, b["y"] + 40))
        assert ev("ES.photos.length") == n + 1 and ev("ES.photos[0].id") == now[0]
        # and back out, onto the drawer
        b = page.locator("#ltDraw").bounding_box()
        _drag(page, page.locator("#esBoard .ltPrint .ph").first.bounding_box(), (b["x"] + 200, b["y"] + 30))
        assert ev("ES.photos.length") == n and ev(f"ltPileOf({now[0]})") == 0
        # Each view keeps its own print size
        ev("() => { $('ltSize').value = 300; $('ltSize').oninput(); }")
        page.click('#esTop [data-view="spreads"]')
        page.wait_for_timeout(500)
        assert ev("$('ltSize').value") != "300" and page.locator("#esBoard .esSpread").count() >= 2
        # Spreads: page 1 is alone on the right; drag the last photo before the first; a pair on facing pages
        assert ev("document.querySelector('.esSpread .esPage.left').classList.contains('blank')")
        last = ev(order)[-1]
        a = page.locator("#esBoard .esPage:not(.blank)").first.bounding_box()
        _drag(page, page.locator(f'#esBoard .ltPrint[data-id="{last}"] .ph').bounding_box(), (a["x"] + 4, a["y"] + 8))
        assert ev(order)[0] == last and page.locator(".ltGhost, .insL, .insR").count() == 0
        page.locator("#esBoard .ltPrint .ph").nth(1).click()
        page.keyboard.press("c")
        page.wait_for_timeout(400)
        pair = ev("ES.photos.filter(p => p.pairWith != null).map(p => [p.id, p.pairWith])[0]")
        assert pair and page.locator("#esBoard .esPages .clip").count() == 1
        assert ev("(() => { const s = document.querySelector('.esPages:has(.clip)'); return [...s.querySelectorAll('.ltPrint')].map(x => +x.dataset.id); })()") == pair
        page.locator("#esBoard .clip").click()                            # a click on the clip unclips
        assert page.locator("#esBoard .clip").count() == 0
        # A pair that opens the essay: its two pages face each other, and every photo is still there
        page.locator("#esBoard .ltPrint .ph").first.click()
        page.keyboard.press("c")
        page.wait_for_timeout(400)
        assert ev("ES.photos[0].pairWith === ES.photos[1].id")
        assert page.locator("#esBoard .ltPrint").count() == ev("ES.photos.length")
        assert page.locator("#esBoard .esSpread").first.locator(".ltPrint").count() == 2
        page.keyboard.press("c")
        # A title in Spreads: Return
        page.locator("#esBoard .ltPrint .ph").first.click()
        page.keyboard.press("Enter")
        page.keyboard.type("Opening")
        page.keyboard.press("Enter")
        assert ev("ES.photos[0].title") == "Opening"
        # T opens the tag box; P does nothing here
        before = ev(order)
        page.keyboard.press("p")
        assert page.locator("#esBoard .clip").count() == 0 and ev(order) == before
        page.keyboard.press("t")
        assert page.is_visible("#tagBox")
        page.keyboard.press("Escape")
        assert page.is_hidden("#tagBox")
        # A mark between two photos opens the photos that would fit there; Esc closes what it opened
        page.click('#esTop [data-view="table"]')
        page.wait_for_timeout(500)
        page.locator("#esBoard .lnk").first.click()
        assert page.is_visible("#esPanel") and "Between no. 1 and 2" == page.inner_text("#esPanelTitle")
        page.keyboard.press("Escape")
        assert page.is_hidden("#esInsp")
        # Notes: open, stay open over a reload
        page.click("#esNotesBtn")
        assert page.is_visible("#ltMFlow") and page.locator("#ltRibbon .b").count() == len(before)
        page.reload()
        page.wait_for_timeout(1500)
        page.get_by_role("button", name="Essays", exact=True).first.click()
        page.wait_for_function(f"ES.id === {app['essay']} && LT.data", timeout=60000)      # the last essay opens by itself
        assert page.is_visible("#ltMFlow")
        page.click("#esNotesBtn")
        # The menu on the name: rename, the list, delete asks first
        page.click("#esNameBtn")
        page.wait_for_selector("#esList .esItem.on")
        old = page.input_value("#esTitle")
        page.fill("#esTitle", "Renamed")
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        assert page.inner_text("#esNameBtn").strip() == "Renamed" and page.is_hidden("#esMenu")
        ev(f"async () => {{ $('esTitle').value = {json.dumps(old)}; await $('esTitle').onchange(); }}")
        page.click("#esNameBtn")
        page.click("#esDelete")
        assert "Delete the essay" in page.inner_text("#grAsk")
        page.locator("#grAsk button", has_text="Cancel").click()
        assert ev("ES.id") == app["essay"]
        page.keyboard.press("Escape")
        assert page.is_hidden("#esMenu")
        # Add photos…: the Library with a bar; what is chosen lands on the table, outlined
        ids = ev(f"async () => {{ const have = new Set([...{order}, ...ltTableIds()]); return (await (await api('/api/library/search?cats=&limit=200')).json()).results.map(r => r.id).filter(i => !have.has(i)); }}")
        page.click("#esAdd")
        page.wait_for_selector("#lbAddBar >> text=Adding photos to")
        page.wait_for_timeout(1500)
        assert page.is_disabled("#lbAddGo") and page.is_hidden("#lbEssay")
        n = ev("ES.photos.length")
        ev("lbSelect(0, {})")
        chosen = ev("lbSel()[0].id")
        page.click("#lbAddGo")
        page.wait_for_function(f"!$('essayView').hidden && LT.data && [...ltIds(), ...ltTableIds()].includes({chosen})", timeout=60000)
        page.wait_for_timeout(600)
        assert ev("ES.photos.length") == n and page.is_hidden("#lbAddBar")
        if chosen in ids:
            assert chosen in ev("ltTableIds()") and ev(f"LT.multi.has({chosen})")
        # Leaving by another tab puts the Library back to normal
        page.click("#esAdd")
        page.wait_for_selector("#lbAddBar >> text=Adding photos to")
        page.get_by_role("button", name="Grade", exact=True).first.click()
        page.get_by_role("button", name="Library", exact=True).first.click()
        assert page.is_hidden("#lbAddBar")
        # Remove the pile: its prints go to Unsorted
        page.get_by_role("button", name="Essays", exact=True).first.click()
        page.click('#esTop [data-view="table"]')
        page.locator(".ltPile .ph1 button").click()
        page.get_by_role("menuitem", name="Remove this pile").click()
        assert ev("ES.piles") == [] and page.locator(".ltPile .ph1").count() == 0
        ev("esSaveNow()")
        page.context.browser.close()
    assert not errors, errors


def test_brush_paints_whatever_was_left_on(app):
    """Erase left on from another photo must not make the brush look broken; a stroke and a click give the flow shown; X never rejects."""
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    peak = """(top) => { const d = PT.m.getContext("2d").getImageData(0, Math.round(PT.h * top), PT.w, Math.round(PT.h * 0.2)).data;
                         let m = 0; for (let i = 0; i < d.length; i += 4) m = Math.max(m, d[i]); return m / 255; }"""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.add_init_script("""localStorage.setItem('fls.guideSeen', '1');
            localStorage.setItem('fls.brush', '{"size":10,"feather":60,"flow":50,"erase":true}')""")
        marks = []
        page.on("request", lambda r: marks.append(r.url) if r.method == "POST" and "mark" in r.url else None)
        page.goto(app["url"])
        page.wait_for_function("S.photos && S.photos.length && S.current && S.edit")
        page.evaluate("setTab('grade')")
        page.get_by_role("button", name="Masks").first.click()
        page.locator("button[data-new=burn]").click()
        page.wait_for_function("PT.m && !$('paintCv').hidden")
        page.wait_for_timeout(1500)
        b = page.locator("#big").bounding_box()
        at = lambda x, y: (b["x"] + b["width"] * x, b["y"] + b["height"] * y)
        before = page.evaluate("S.afterSrc")
        page.mouse.move(*at(0.3, 0.3)); page.mouse.down(); page.mouse.move(*at(0.7, 0.3), steps=20); page.mouse.up()
        assert 0.4 < page.evaluate(peak, 0.2) < 0.65
        page.wait_for_function("S.adjust.masks[0].id")                       # kept
        page.mouse.move(*at(0.5, 0.7)); page.mouse.down(); page.mouse.up()
        assert 0.4 < page.evaluate(peak, 0.6) < 0.65
        slider = page.locator(".maskCard .slider", has_text="Exposure").locator("input")
        slider.evaluate("e => { e.value = -2; e.dispatchEvent(new Event('input')); }")
        assert page.evaluate("getComputedStyle($('paintCv')).opacity") == "0"     # the red steps aside while you judge
        page.wait_for_function("b => S.afterSrc && S.afterSrc !== b", arg=before)
        page.mouse.move(*at(0.5, 0.5))
        assert page.evaluate("getComputedStyle($('paintCv')).opacity") != "0"
        page.keyboard.press("x")
        assert page.evaluate("PB.erase") and page.locator(".maskCard .erase").text_content() == "Stop erasing"
        full = page.evaluate(peak, 0.2)
        for _ in range(3):
            page.mouse.move(*at(0.2, 0.3)); page.mouse.down(); page.mouse.move(*at(0.8, 0.3), steps=25); page.mouse.up()
        assert page.evaluate(peak, 0.2) < full / 2
        page.keyboard.press("Escape")
        page.locator(".maskCard .edit").click()                              # opened again: paints, not erases
        assert not page.evaluate("PB.erase")
        page.wait_for_timeout(500)
        assert not marks, marks
        browser.close()
