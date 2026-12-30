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
from filmlook.library import db, essay, index, marks, scan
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
marks.set_mark(con, ids[0], flag="pick", rating=3)
eid = essay.create(con, "E2E test essay", {"type": "photos", "ids": ids}, target=6)
essay.set_order(con, eid, ids)
folder = con.execute("SELECT folder_id FROM photos LIMIT 1").fetchone()[0]
print(len(ids), eid, folder)
"""


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    env = {**os.environ, "FILMLOOK_LIBRARY": str(tmp / "library"), "PLAYWRIGHT_BROWSERS_PATH": str(BROWSERS)}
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
            $("imLib").click(); await new Promise(r => setTimeout(r, 3000));
            if (L.total !== 3) throw new Error("imported shoot shows " + L.total); }}""")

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
        tab("Cull")
        page.wait_for_timeout(1500)
        page.evaluate(f"""async () => {{ const r = await (await api("/api/cull/start", esJSON({{ scope: {{ folder_id: {app['folder']},
            categories: [] }}, label: "E2E" }}))).json();
            await cuLoad(r.session); await new Promise(r => setTimeout(r, 2000));
            cuTag(true); await new Promise(r => setTimeout(r, 800)); tagClose();
            await cuZoom(cuGroup().ids[0], 0.5, 0.5); cuZoomClose();
            cuCompare(); await new Promise(r => setTimeout(r, 2500)); cuCompareClose(); }}""")

        # Grade: open a photo, click every tool tab, crop screen + auto-straighten, camera-JPG check, masks list
        tab("Grade")
        page.wait_for_timeout(2500)
        page.evaluate("""async () => { if (!S.photos.length) return;
            await select(S.photos[0]); await new Promise(r => setTimeout(r, 2500));
            for (const k of ["adjust", "tone", "masks", "out", "crop", "look"]) { gradeTab(k); await new Promise(r => setTimeout(r, 400)); }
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
            await gradeTag(); await new Promise(r => setTimeout(r, 800));                 // tagging from Grade (K)
            $("tgIn").value = "Grade tag"; $("tgDone").click(); await new Promise(r => setTimeout(r, 1500));
            if (!$("gTag").textContent.includes("Grade tag")) throw new Error("Grade tag label: " + $("gTag").textContent);
            gradeStep(1); gradeBW(); gradeBW();
            tickThumb(S.photos[0], true); tickThumb(S.photos[Math.min(1, S.photos.length - 1)], true, true);   // Shift-click range
            window.confirm = () => true; $("copyExport").click();                       // copy grade + export ticked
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
            if (!S.stale.has(S.current) || $("grBack").hidden) throw new Error("changed grade not shown as out of date / no Back button");
            await grBack(); await new Promise(r => setTimeout(r, 1500));
            if (S.adjust.contrast !== 0.2 || S.adjust.whites !== 0.1) throw new Error("Back to exported version: " + JSON.stringify(S.adjust));
            if (S.stale.has(S.current) || !$("grBack").hidden) throw new Error("still out of date after Back to exported version");
            const back = (await (await api("/api/library/search?" + q({ q: "", cats: "", limit: 200, graded: "stale" }))).json()).results;
            if (back.some(r => r.id === pid)) throw new Error("Library still says edited since export");
            const rec = await (await api("/api/library/recent?days=7")).json();         // Recent work shelf + view
            if (!rec.total) throw new Error("recent work is empty after an export");
            await lbShelfLoad(); await lbRecentOpen(rec.results[0].id); lbCloseViewer();
            $("lbMode").value = ""; lbFilterUI();
            await api("/api/dragfile?" + q({ name: S.photos[0] }));                   // the JPG copy used to drag a photo out
            await api("/api/library/dragfile/" + (await (await api("/api/library/search?cats=&limit=1")).json()).results[0].id);
            await api("/api/render?" + q({ name: S.photos[0], look: S.look, edge: 400, adjust: JSON.stringify({ masks: [
              { kind: "brush", id, exposure: 0.5 }, { kind: "linear", exposure: -0.5 }, { kind: "radial", exposure: 0.5 }] }) })); }""")

        # Essays: the test essay and every panel (AI ones only show their buttons; nothing is sent to Claude)
        tab("Essays")
        page.wait_for_timeout(1500)
        page.evaluate(f"""async () => {{ await esLoad({app['essay']}); await new Promise(r => setTimeout(r, 2500));
            for (const p of ["check", "ai", "pairs", "bench", "fill", "export", "book", "contact", "publish", "brief"]) {{
                await esPanel(p); await new Promise(r => setTimeout(r, 1500)); }} }}""")
        # Finish: the sheet with the ready-check and one card per output; a card shows its settings; Esc closes it.
        # ⋯ opens the essay's settings (look, versions, arrange style, brief).
        page.click("#esExport")
        page.wait_for_selector("#fnReady >> text=frames in order")
        assert page.locator("#fnCards .fnCard").count() == 5
        page.click('#fnCards [data-k="book"]')
        page.wait_for_selector("#fnBody >> text=Make book PDF")
        page.keyboard.press("Escape")
        assert page.is_hidden("#fnSheet")
        page.click("#esMoreBtn"); page.click('#esMoreMenu [data-set="look"]')
        assert page.is_visible("#esInLook")
        page.keyboard.press("Escape")
        assert page.is_hidden("#esSet")
        # The light table: prints in the strip, the guide, drag a print down to the table and back up, a title on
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
        page.wait_for_timeout(500)                                        # the print glides down to the table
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
        page.click('#esTop [data-view="strip"]')
        # Pairs: drop print 3 on the right edge of print 1 → clipped together (saved); the book puts them on facing
        # pages (a blank page 1 first), the slideshow gets one side-by-side slide; the right-click menu; Undo unclips.
        page.wait_for_timeout(500)                                        # prints glide into the strip first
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
            return [ES.view, document.querySelectorAll("#esBoard .esPage.flash").length, facing].join(" "); }""")
        assert sbs == "spreads 2 true", sbs
        # Essays from a tag: the tag list, its actions, add all to the open essay, then remove the tag
        page.evaluate("""async () => { await esTagsDraw(); $("esTags").querySelector('[data-t="Grade tag"]').click();
            await new Promise(r => setTimeout(r, 800)); $("esTagAdd").click(); await new Promise(r => setTimeout(r, 2500));
            await api("/api/tags/delete", esJSON({ old: "Grade tag" })); await esTagsDraw(); }""")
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


def test_single_frame_from_library_grade_and_essays(app):
    """Add a photo to the Single frames page of a pretend website (tests/fake_wp.py), by clicking."""
    from playwright.sync_api import sync_playwright
    sys.path.insert(0, str(Path(__file__).parent))
    from fake_wp import FakeWP
    from filmlook.publish import page_images
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS)
    wp = FakeWP()
    (app["library"] / "publish.json").write_text(json.dumps({"site": wp.url, "user": "andrew"}))
    errors, asked = [], []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: (asked.append(d.message), d.accept()))
            page.add_init_script("localStorage.setItem('fls.guideSeen', '1')")
            page.goto(app["url"])
            page.wait_for_timeout(2000)
            page.get_by_role("button", name="Library", exact=True).first.click()
            page.evaluate("""async () => { $("lbMode").value = ""; $("libq").value = ""; await runSearch(); lbClearSel(); }""")
            assert not page.is_visible("#lbSingle")                       # only with exactly one photo selected
            page.evaluate("""async () => { $("libq").value = "25-05-04-18-15-02"; await runSearch(); }""")     # a photo's number
            assert page.evaluate("L.photos.map(p => p.name).join()") == "25-05-04-18-15-02.jpg"
            assert "1 photo with" in page.inner_text("#lbSub")
            page.evaluate("""async () => { $("libq").value = ""; await runSearch(); }""")
            page.evaluate("lbSelect(0, {})")
            page.click("#lbSingle")
            page.wait_for_selector("#sfCap")
            page.fill("#sfCap", "run rain run")
            page.wait_for_function("document.querySelector('#sfBody .pic').naturalWidth > 0", timeout=60000)
            assert "1200 × 800" in page.inner_text("#sfFrom") and "On your website: 25-05-04-18-15-" in page.inner_text("#sfFrom")
            assert "This picture is small" in page.inner_text("#sfBody")
            if os.environ.get("FLS_SHOT"):
                page.wait_for_timeout(500)
                page.screenshot(path=os.environ["FLS_SHOT"])
            assert not wp.media                                           # nothing sent before confirming
            page.click("#sfGo")
            page.wait_for_selector("#sfBody >> text=Added. Single frames now has 4 photos", timeout=60000)
            assert "live Single frames page" in asked[0] and "run rain run" in asked[0]
            assert wp.media[2000]["caption"] == "run rain run" and page_images(wp.raw) == [42, 50, 43, 2000]
            assert wp.media[2000]["bytes"][:2] == b"\xff\xd8"
            page.click("#sfClose")
            page.click("#lbSingle")                                       # the same photo again: warned
            page.wait_for_selector("#sfBody >> text=already on the page")
            page.keyboard.press("Escape")
            assert page.is_hidden("#sfBox")
            # Essays → Output → Single frame, placed first
            page.evaluate(f"async () => {{ setTab('essay'); await esLoad({app['essay']}); await esPanel('single'); }}")
            page.click(".sfPick button:nth-child(3)")
            page.wait_for_selector("#sfCap")
            page.select_option("#sfPos", "start")
            page.click("#sfGo")
            page.wait_for_selector("#sfBody >> text=now has 5 photos", timeout=60000)
            assert page_images(wp.raw) == [2001, 42, 50, 43, 2000]
            page.click("#sfClose")
            page.keyboard.press("Escape")                                 # and the Finish sheet it opened from
            assert page.is_hidden("#fnSheet")
            # Grade: the button opens the same box
            page.get_by_role("button", name="Grade", exact=True).first.click()
            page.wait_for_timeout(2500)
            page.click("#gSingle")
            page.wait_for_selector("#sfCap")
            # WordPress refuses the login: said plainly, and nothing changes
            page.click("#sfClose")
            wp.reject = True
            page.click("#gSingle")
            page.wait_for_selector("#sfBody >> text=didn't accept")
            page.click("#sfSet")
            page.wait_for_timeout(1500)
            assert page.is_hidden("#sfBox") and len(wp.media) == 2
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
            const before = S.stale.has(S.current) && !$("grBack").hidden;
            $("grBack").click(); await new Promise(r => setTimeout(r, 2000));
            const st = (await (await api("/api/state")).json()).stale;
            return { before, stale: S.stale.has(S.current), hidden: $("grBack").hidden, look: S.look, crop: S.edit.geometry.crop, server: st.includes(S.current) }; }""")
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
            out.offered = !$("grBack").hidden;
            $("grBack").click(); await w(2000); out.back = pts(); out.crop = S.edit.geometry.crop; out.stale = S.stale.has(S.current);
            out.saved = (await (await api("/api/edit?" + q({ name: S.current }))).json()).grade.adjust.masks[0].cx;
            grUndo(); await w(500); out.undone = pts();
            return out; }""")
        browser.close()
    assert not errors, errors
    assert r["offered"] and r["moved"] != r["exported"]
    assert r["back"] == r["exported"] and r["saved"] == 0.3 and r["crop"] == [0.1, 0.2, 0.6, 0.6] and not r["stale"]
    assert r["undone"] != r["exported"]
