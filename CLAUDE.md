# Pyro Lab (formerly Film Look Studio)

Version in `filmlook/__init__.py` (`__version__`, now 0.2.7; shown in ⚙ Settings and About). Bump it for each
release to friends. The Python package stays `filmlook`; the bundle id stays com.andrewchew.filmlookstudio (keeps
WKWebView prefs and macOS permissions). Keychain service names are still "Film Look Studio – …" (internal).

- Renaming from the old name: `filmlook.app_folder()` only *chooses* the new folder or the old one; it never moves
  anything (importing the code from tests/PyInstaller once moved the live library under a running app). The one-time
  rename of ~/Library/Application Support/Film Look Studio and ~/Pictures/Pyro Lab Essays happens only in
  `mac-app/launch.sh start`, before the server starts. A stray, empty "Film Look Studio" support folder from that
  incident (30 Nov 2026) was left in place.
- Standalone app for friends: `mac-app/make_dmg.sh` → dist/Pyro Lab <version>.dmg (~180 MB, Apple Silicon, ad hoc
  signed, not notarised: friends use Privacy & Security › Open Anyway; see the dmg's "Read me first.txt"). PyInstaller
  (`packaging/pyrolab-server.spec`, entry `packaging/pyrolab_server.py`, sets SSL_CERT_FILE to certifi) puts the
  server in Contents/Resources/server; exiftool (Homebrew libexec, perl modules Image + File, shebang /usr/bin/perl) in
  Resources/exiftool, put on PATH by Resources/launch.sh. Built-in looks only (not looks/user); in the frozen app user
  looks are saved in <library>/looks. The search model (~1.4 GB) downloads on the first scan. Nothing personal goes in.
- Publish is hidden unless ⚙ Settings › Website › "Show Publish" is on (`show_publish`; default on only where a
  website was connected before). `body.nopub` (`noPub()`) hides #lbPublish and `.pubOnly`;
  the Publish tab stays, for files (JPG folder, book, contact sheet).

- Open recipe (Grade, `#grOpen` / `grOpen`, `.recipeOnly`) is hidden unless ⚙ Settings › Pyro Proof is ticked (`show_recipe`, default off so
  friends don't see it; `body.recipes` shows it). It sets a `.recipe.json` chosen by hand (from Pyro Proof, or one beside an export) on the
  current photo: `POST /api/open_recipe` → `exported.open_recipe` only checks and answers (look, adjust, geometry, `other` photo, `look_changed`);
  the page asks, then saves (`grSetWithCrop`, shared with ↩ Back to exported version). Crop first, grade second: `saveEdit` moves the masks present at that moment (`refitMasks`), and a recipe's masks
  are already right for its own crop. Pyro Proof writes the photo's name in `grade.photo`.

Local app that applies film looks to RAW (DNG) photos, previews them, and exports
full-resolution JPGs. Owner: Andrew (street photographer, Leica Q3 43, macOS).

- When Andrew asks for grading help (suggest a look, tweak in plain English, match a
  reference or a photographer, export, make a LUT), use the `grade` skill.
- Mac app: `mac-app/make_app.sh` builds /Applications/Pyro Lab.app + a Desktop alias (removes the old Film Look Studio.app it built): a native Swift app
  (`mac-app/PyroLab.swift`, swiftc; project folder in Info.plist FLSProjectDir) with its own window (WKWebView on
  http://127.0.0.1:8765, size remembered), Dock icon and menu bar (Edit, View zoom/reload, Help › Open in Browser / Show
  Log). It runs `mac-app/launch.sh start` (server in the background with `--auto-stop`, log in ~/Library/Logs/Pyro
  Lab.log; readiness checked over HTTP — lsof triggers macOS permission prompts). ⌘Q / closing the window posts
  `/api/quit`; if a job runs it finishes in the background. The page hides its Quit button there (`NATIVE`, via the
  `fls` message handler). JS alert/confirm/prompt, file choosers, downloads (→ ~/Downloads) and other sites / new
  windows (→ default browser) are handled by the Swift delegate. `--auto-stop` stops after 10 min with no page open
  (pages hit `/api/ping` every minute), never while a job runs. Sleep-aware: a watcher step longer than 90 s (Mac asleep) restarts the 10-minute count (Dec 2026: it stopped under an open window after a sleep → "Load failed" on card insert). If pings fail twice, or on wake (`didWake`), the page posts `restart` / the app checks /api/ping and runs launch.sh start + reloads (`restartServer`). Rebuilding changes the ad-hoc signature, so macOS
  asks for Documents / Removable Volumes again: change launch.sh or the page instead when possible.
- Colours: every colour in index.html comes from the :root tokens (dark) and their `prefers-color-scheme: light`
  twins, so the page follows the Mac's Appearance; canvases read them with `cssVar()`. Overlays on photos stay dark.
- Run the app with `./studio <command>` (see `./studio -h`). First-time setup: `./setup.sh`.
- Never modify or delete source RAW files; exports go to `graded/` next to them.
- Import (Nov 2026, Andrew agreed) is the ONLY place the app writes into photo folders besides exports: it creates NEW files in the
  shoot folder he chooses, never overwrites / changes / deletes anything, and only reads the card.

## Code map

- `filmlook/raw.py` – RAW decode (rawpy/LibRaw) to linear sRGB, auto exposure metering. Grade's auto exposure
  (`engine._auto_gain`, METER_VERSION 4) matches the camera's embedded preview (median), else the meter.
  `pipeline.base` brightens with g·x/(1+(g−1)x): mid-tones lifted, the sensor's white stays white (a plain
  gain + shoulder blew out skies). Cached previews re-meter once when METER_VERSION changes.
- `filmlook/dng.py` – DNG lens corrections LibRaw skips (WarpRectilinear, FixVignetteRadial, DefaultCrop).
- `filmlook/pipeline.py` – the grade: base render → per-pixel look → grain/vignette. Tone: S-curve,
  shadows/highlights, black/white, then `tone.curve` (look) and `tone.user_curve` (Grade tab's curve;
  monotone cubic, `curve_table`). `engine.render_threaded` splits renders over cores (identical output).
  Grade zoom: full-size decode warmed in the background on open (`/api/warm_full`, `engine.warm_full`);
  `raw.decode(quick=True)` uses 1-pass X-Trans for Fuji zoom (exports keep 3-pass).
- `filmlook/recipes.py` – JSON looks in `looks/` (built-in) and `looks/user/` (saved), `extends`, overrides.
- `filmlook/engine.py` – cached previews, contact sheets, strip-based full-res export with EXIF copy.
- `filmlook/lut.py` – bake a look to a 3D LUT (.cube export; also speeds up exports).
- `filmlook/reference.py` – make a look from a reference image (OKLab statistics transfer).
- `filmlook/geometry.py` – crop & straighten (flips/90° -> fine angle -> crop as fractions; slot for
  perspective). `filmlook/edits.py` stores edits in the library DB (`edits`, keyed drive + path),
  never in the photo. Preview, thumbnails, export and the CLI all apply them. Grade-tab grades (look +
  adjust incl. curve) are remembered per file in `grades` (`edits.get_grade/put_grade`); batch export
  (`own`) and essay exports use them; the Library shows Edited (graded in app, not exported).
- JPGs open in Grade too: `raw.decode` handles them and `pipeline.base(display=True)` keeps a
  neutral JPG unchanged (no auto exposure / contrast).
- `filmlook/server.py` + `static/index.html` – local browser app (127.0.0.1 only): Library (search + browse in one, sidebar filters; Show: Worth a
  second look / On this day via `/api/library/second` → `secondlook.suggestions(undecided=True)`), Cull,
  Grade and Essays tabs, in workflow order (the old Second look tab was removed; its views live in the Library). Library → Cull this shoot /
  Grade picks; Library Browse = a Finder-style tree (`lbTreeDraw`: year folders open / close, state in
  localStorage fls.treeOpen; the hidden `#lbWhere` select still holds the value). The viewer's Open in Grade opens just that
  photo (a one-photo collection via `/api/library/grade`), not its folder. Cull frames lay out in the grid that shows them
  largest (`cuLayout`, e.g. 2×2 for four landscape frames). Groups of more than 4 frames go page by page (`CU_PAGE`, ‹ › in the footer), and
  P picks and stays in every group (moves to the next frame) so several can be picked; Shift+P (or Shift-click ✓ Pick) picks and goes to the next group (`cuPick(next)`). Each card
  has ✓ Pick / ✕ buttons; cards are as wide as their photo (`cuFit`) and rejects are only lightly faded. Review picks
  (Cull top bar and the Cull finished page, `cuPicksMode`) shows all the cull's picks as one virtual group (`CU.picks`, returned by
  `cuGroup`) in the same cards, 4–12 per page (`cuPage`); X rejects, Esc goes back. B toggles a black-and-white preview in Cull. Library search box sits wide above the grid (⌘F); the grid hides
  file names unless Show file names is ticked (fls.names) and marks are small round icons (✓ ✕ G E). Grade: RGB histogram with
  clipping warnings at the top of the side panel (`drawHisto`), sliders grouped Light / Colour / Effects / Detail (`SLIDER_GROUPS`).
  Cull summary lists `cull.second_look` frames. Cull Compare (C / Compare button): two frames of the
  group at 100% from `/api/cull/full`, panned together by a shared centre fraction (`CMP`); P/X/0–5 mark the chosen side.
- `filmlook/library/` – searchable archive. Database + thumbnails live in
  `~/Library/Application Support/Pyro Lab/` (internal disk; never write next to photos).
  `db.py` schema (photos ← files, sidecars, embeddings; later features attach to `photos.id`),
  `drives.py` (drives by volume UUID; offline = not mounted), `scan.py` (incremental, stoppable),
  `pairing.py` (RAW + copies + exported JPGs = one photo; a camera JPG from RAW+JPG mode — firmware in
  Software, modify time = capture time, no editor history, not in graded/ — joins as role 'camera' and doesn't
  make the photo graded; the app's exports get Software=Pyro Lab <version>; old exports say Film Look Studio), `sidecars.py` (ON1/XMP, read only),
  `thumbs.py` (embedded RAW previews), `vision.py` (SigLIP 2 on MPS, categories),
  `index.py`, `search.py` (`file_name_in`: a number / file name / web address finds that photo exactly; `understand` splits a search: years/months filter, colour words use `colours.py`
  shares (B&W = graded versions via `colours.graded_bw`), shoot-folder words boost that shoot, the rest goes
  to SigLIP; near-identical frames of a shoot are grouped at the end with "+N alike"; `like`/`unlike` ids = the Library's More like this / Not this steering,
  z-scored photo likeness added to / taken from the words' scores), `service.py` (background scan job for the app),
  `quality.py` (focus/motion/exposure from embedded previews, burst groups),
  `secondlook.py` (second-look finder: cross-fitted taste model + zero-shot appeal; keep/dismiss in `picks`).
  `scene.py` (Apple Vision via pyobjc: people/faces/eyes/pose/subject -> culling features),
  `cull.py` (groups, within-group ranking + reasons, sessions, learning weights from picks),
  `marks.py` (THE place for pick / reject / stars: Cull, Second look "Keep" and the Library all
  use it, so they always agree; every change is logged in `cull_log`).
  `browse.py` (Library's shoot list / graded thumbs / Finder helpers: "Show in Finder" selects originals +
  copies + sidecars via osascript so YOU delete in Finder — the app never deletes; after a rescan,
  photos whose original is gone can be forgotten; no scan needed: `browse.recheck` / `/api/browse/recheck` stats the shown photos'
  files after every Library list (`lbRecheck`) and when the window regains focus, flipping `files.missing` both ways). `pairing.py` accepts whole-hour time-zone
  shifts when names match (-IG exports); `scan.merge_into_owner` keeps marks/essay places on merge.
  `essay.py` (photo essays: display image = newest graded export else library thumb; per-photo
  shape/colour/light/gesture/pace features; shot size `shot_scale` (close/medium/full/wide + sure: Vision
  person height, face size, feet/knees from pose; else SigLIP prompts z-scored over the library; SCALE_VERSION
  re-labels cached features; unsure sizes are never claimed in reasons); pairs (rhymes + contrasts, ranked per type, good/bad
  marks); sequence styles flow / time / mood with locked positions; fill-the-gap; leave-outs;
  versions; `choose` / `create_from_brief` / `bench` / `replacements` / `rechoose`: best-N from a pool to a
  brief with variety, B&W via `is_mono`, theme words steer; Library → Make an essay / Add to essay…). Essays tab: table / wall / spreads (page 1 alone on the right), drag, lock,
  undo, versions. `essay_out.py`: PDF contact sheet (thumbnails, works offline) and numbered export
  (01_title.jpg: graded JPG resized, else RAW + essay look + crop via `engine.render_full`) into a
  new folder under ~/Pictures/Pyro Lab Essays; waits while a drive is offline. `essay_book.py`:
  print-ready book PDF (A4 / 8x10, portrait / landscape; border or full-bleed; cover, captions (title · date taken, as the website: `_caption`), page
  numbers, index, 3 mm bleed with TrimBox) following the spreads, 300 dpi, streamed page by page
  (own tiny PDF writer, one JPEG per page). `printing`: screen / printer (cover + inside pages files) / duplex /
  zine-a5 / zine-a4 (`reading_order` adds the blank inside cover; `imposition` = booklet order, portrait pages
  two per A4 / A3 sheet); pages render to a temp folder first; `job['howto']` = the printing steps shown when done. Library also shows a new-shoot notice (`scan.new_shoots`).
- `filmlook/library/craft.py` – photobook craft: 13 guidelines from classic street photobooks (Frank, Cartier-Bresson,
  Klein, Levitt, Koudelka, Moriyama, Parr, Leiter, Webb, Davidson) as `score` (styles classic / quiet /
  juxtaposition / flow weigh them) and `check` (the Essays → Arrange → Check list; `failures` per rule for Fix).
  Busy is relative to the essay; motifs = SigLIP prompts z-scored over the library (theme motifs in >40% ignored);
  heroes (≈1 in 8 strongest) get a spread alone in the book PDF (`heroes=True`); `make_book(preview=True)` = small pages from thumbnails for the Book panel's Preview. `essay.sequence` optimises
  `craft.score` for every style but time; `essay.craft_check` / `craft_fix` back /api/essays/{id}/check and /fix.
- `filmlook/publish.py` – WordPress publishing (REST API + Application Password in the macOS Keychain; site/user
  in LIBRARY_DIR/publish.json). Publish tab: post details saved in essays.source.publish, local
  preview, Upload as draft = web JPGs (GPS stripped) to the Media Library + a DRAFT post copying the
  site's essay layout: Gallery style `carousel` (default; Spectra Image Gallery carousel, `SPECTRA_GALLERY`, from "Fire Dragon
  Festival 2026") or `slideshow` (Spectra container 89% + Visual Portfolio fade slider, `VP_SETTINGS`, from "Bedok Jetty"). Only ever adds
  media and drafts; never edits or deletes site content, with one exception Andrew chose (21 Dec 2026):
- Single frame (`publish.upload_single`, /api/publish/single; see Publish below): one photo + Media Library caption onto the LIVE Single frames page (slug
  single-frames) after a confirm. `add_to_gallery` splices one wp:image block into the wp:gallery and changes nothing else; refuses
  galleries it can't add to safely, before uploading. The old page is kept in LIBRARY_DIR/website-backups. `single_item` picks what is
  sent = the latest work: newest full-size export, or the RAW + saved grade when that's newer / never exported (`newer`); the right side shows
  the file, date, size, a warning under 1600 px, and /preview renders exactly that. Uploaded name = the graded file's name (starts with the
  number: the theme reads the date from it); `unique_name` adds -2 if ever used before (LIBRARY_DIR/website-names.json), because browsers
  cache a photo's address for 7 days. The site has LiteSpeed Cache: `visible` False → it says to Purge All.
  Tests only ever use tests/fake_wp.py (and a fake `security` for the Keychain in e2e), never the real site.
- Live theme since Dec 2026: "andrewchew-folio-photobook" 1.1.0, hand-edited so stories show "caption · 1 Dec 2026" (not the time). Also: home title over the
  hero photo, square mounts on Single frames (nothing trimmed).
- Website redesign (Nov 2026): his own theme "Andrew Chew Folio" (dark, Archivo/Inter/IBM Plex Mono). Sections = categories Stories (14),
  Archive (15), Lab (16); Single frames is a PAGE (1652) with one gallery, not a category. Old Street works (7) / Eclectic (8) are empty
  and hidden in the Section picker (photo sections first, other non-empty categories under Other; a saved removed one switches to Stories).
  The theme lays out a story's photos itself from the gallery block (any style): rows `publish.story_rows` (1,2,2,1,3 repeating; a
  leftover single joins the row before, max 3), captions "01 / 12" + EXIF time, all paragraphs (intro + closing) above the photos;
  date line `publish.story_date`. Preview (/api/essays/{id}/preview) imitates it using the live theme style.css from his site.
- `filmlook/appsettings.py` – ⚙ Settings: defaults (look, export size/quality), storage (preview cache
  capped, default 4 GB, trimmed on start and as it grows; views; old DB copies), backups of your work to
  <drive>/Pyro Lab Backups (older ones in Film Look Studio Backups) (newest 10). Header: activity indicator (`/api/activity`), ? shortcuts.
- Grade: undo/redo, copy/paste a grade, double-click
  a slider to reset, list filter, Next not graded, before/after split; when a camera JPG sits beside the RAW
  (`server._camera_jpg`, `pairing.is_camera_jpg`), Hold: camera JPG (J) and Split camera JPG / grade
  (`/api/render?source=camera`: the JPG as shot, with the photo's crop).
  Grade side panel sections fold by their headings (and Tone curve / Colour mixer / Masks boxes; `foldSetup`, state
  in localStorage fls.gradeFold; badges show masks / mixer in use); the status line sits at the top of the aside so
  it shows in crop mode too. Colour mixer (HSL: Hue / Saturation / Luminance × 8 bands) = adjust `hsl` → recipe `color.user_hsl`, applied after the
  look's own `color.hsl` with sharper tent bands (`pipeline._tent_weights`; looks keep their soft bands). Colour looks only.
  Detail sliders (Noise reduction / Colour noise / Sharpen) = adjust → recipe `detail` → `detail.py` on the neutral image
  (before the look, so grain isn't touched), sized in full-res pixels via `detail_scale`; strips / tiles borrow
  `detail.margin` rows of context (`pad`) so exports have no seams. Invisible at fit size: judge at 100%.
  Crop & straighten → Auto-straighten: `straighten.estimate` (Canny + fine Hough on near-vertical lines, robust fit
  lean = tilt + k·offset so keystone from looking up isn't read as tilt) via `/api/auto_straighten`; below
  `straighten.SURE` confidence it only reports. Checked against Andrew's hand-set angles: within 0.5° on 11 of 17.
  Masks (subject / people / sky) = adjust `masks` [{kind, invert, exposure, contrast, warmth, saturation}] → recipe
  `masks` → `pipeline.local` at the end of `pipeline.render` (after the look strength). `masks.py`: found once per photo
  on a 1536 px neutral preview (Vision foreground instances; people = instances overlapping VNDetectHumanRectangles +
  person instance + person segmentation; sky = blue / pale smooth regions touching the top edge), guided-filter edges,
  cached as PNGs in LIBRARY_DIR/masks. `masks.alphas` maps them onto any box of the final frame (crop/straighten
  applied), so `engine._masks_at` feeds previews, zoom tiles and export strips alike. `/api/mask_info`, `/api/mask_overlay`.
- `filmlook/claude_ai.py` – Claude in the app (phase 2): API key only in the Keychain (⚙ Settings → Claude, checked free via
  models.list), Anthropic SDK, model claude-opus-5-5 with `fallbacks: "default"`, structured JSON answers (`ask_json`),
  photos sent only as ≤1024 px re-encoded JPEGs (no EXIF/GPS), cost per call logged by month in LIBRARY_DIR/claude_usage.json.
  `library/essay_ai.py`: Essays → Arrange → AI editor — Claude reviews the essay like a photobook editor (overall,
  opening, ending, keep/maybe/cut + note + caption per photo, moves, 3 titles, intro draft), saved in
  essays.source.ai_review; apply moves / remove / captions → titles / title + intro → the website post. The AI box's notes use `.esCheck.aiSec` (never faded like passed
  checks). `ltTakeReview` copies a new review into LT.data (review incl. titles + intro, per-photo verdicts) so the side panel's "Your AI editor said"
  (with title ideas + intro, Use buttons `.pubOnly`) follows it at once; `/table` also returns titles + intro.
  `grade_ai.py`: Grade → Describe the grade — Claude sees the current render + settings + your looks and returns a
  complete grade (look, sliders, colour mixer, masks; curve kept), clamped to the slider ranges (`/api/grade_ai`); the page
  applies it as one undo step.
  Alt text: Publish → Write alt text with Claude (`essay_ai.write_alt_text`, one request for the essay, effort low) →
  publish.alt {photo_id: text}, editable in the Publish panel; Upload as draft sets each photo's WordPress alt_text from it.
- exiftool: always via `engine.exiftool_path()` (PATH, else Homebrew). The Mac app gives the server the Mac's bare PATH, so
  `shutil.which` alone missed Homebrew's: 24 Oct – 27 Dec 2026 the app's exports (115 in graded/) and website uploads had no EXIF
  (no date / camera). Website uploads: `publish.web_name` adds the camera-style date stem to the file name (the theme's `ac_frame_ts`
  reads the date from the name first), and `_save_web` sets CreateDate from DateTimeOriginal (WordPress's created_timestamp).
- PyTorch model calls must go through `vision` (one at a time: concurrent MPS use segfaults).
- The app's open folder / collection is global server state: test on another port (e.g. 8766).
- Library CLI: `./studio library add|scan|status|search|folders`.

## Checks

```bash
.venv/bin/python -m pytest -q
FLS_E2E=1 .venv/bin/python -m pytest tests/test_e2e.py -q   # before every upload: clicks through every tab
```

`tests/conftest.py` points FILMLOOK_LIBRARY at a temp folder for every test (before Dec 2026 the TestClient tests used his real library).
`scan.forget_photo` must clear every table that references photos (photo_tags was missing → "Remove from the library" failed with FOREIGN KEY on tagged photos); merges carry tags over (`carry_tags`).

`tests/test_e2e.py` runs the app on a throwaway library (FILMLOOK_LIBRARY in a temp folder, generated JPGs) in
Playwright's headless Chromium (`.playwright-browsers/`, not in git; `PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers
.venv/bin/python -m playwright install --only-shell chromium` to reinstall) and fails on any /api/ 404 / 5xx or page
error. Extend it when adding a tab, panel or button that calls the server.

- Cull Compare: Shift-click two frames (`CU.chosen`) then Compare; ‹ › on each side (`cmpStep`); photos are scaled by `cmpScale` so small previews can always be panned; `cuBW` button / B key toggles black & white. Cards no longer show PICK/REJECT tags (the Pick/✕ buttons show state); `cuFit` sizes columns to `max-content` once all photos are measured, and `cuLayout` uses the median aspect.
- **Grade, new design (stage 3, Dec 2026, branch `redesign`; replaces the older Grade layout notes in this file):** `main#gradeView` = bar (`#grTop.modeBar`: Back to Library,
  shoot, `#grSub` drawn by `grBar`, ‹ Next ›, Next not graded, Undo / redo, ⋯ `#grMore` = Back to the exported version (`grCanBack`) + Single frame… (`gradeSingle`) + strip, gold `#grExport` → `exportMenu`)
  over `#grBody` (`#center` = `#stage`, `#zoomBar` (three `.grp`, same look as the large photo's), `#film`; `#grSide` = marks / histogram / tabs / look name + Reset all, `#gScroll` with the panes, `#gFoot`).
  Tabs: look, adjust (tone curve buttons on top, `curveShow` opens the graph), mixer, masks, crop (clicking it starts cropping); a dot = in use (`tabDots`). Every slider but Exposure shows out of 100 (`showVal`; stored values unchanged).
  Reset all = look, sliders, curve, mixer, masks off, crop kept, one undo step. T tags (never ticks, K gone); tick with the box or ⌘-click. Filter = `S.filmF` via `#filmBtn`. Questions use `grAsk`, menus `popMenuAt`.
  Save look leaves masks on the photo, not in the look. Tests: `test_grade_screen`; tests set FILMLOOK_USER_LOOKS, or a saved look lands in looks/user.
- Grade layout: photo in the centre, photo list as a filmstrip under it (`#film` inside `#center`: filter / Next not graded / Tick all in `.filmHead`; wheel scrolls sideways; `\` or ▾ Photos hides it, fls.filmHide; `thumbInView` keeps the current one centred), looks as a two-column grid in the Look tab (`#looks`; previews keep the photo's own shape, portrait too, always two columns).
- Grade side panel = a tool strip (`#gTabs`: Look · Adjust · Tone · Masks · Crop · Export; `gradeTab`, remembered in fls.gradeTab) over panes
  (`.gpane`), with the histogram pinned on top (`#gHead`) and Undo / Redo / Copy / Paste pinned below (`#gActions`). Badges via `tabBadge`.
- Drawn masks (Masks tab): Dodge / Burn / Brush (`kind: "brush"`: a painted grey picture of the cropped frame, ~1024 px, uploaded by the page to
  `POST /api/brush` (`masks.save_brush`, LIBRARY_DIR/masks/brush/<id>.png); the grade only keeps the 16-hex `id`, so every stroke is a new id and
  Undo steps stroke by stroke), plus Linear and Radial gradients (a few fractions of the final frame; handles in `#shapeSvg`; formulas in
  `masks._shape_alpha` and the page's `shapeAlpha`, keep them identical). They use the same four sliders as the automatic masks
  (`recipes._mask_entry` validates; `masks.alphas` renders previews, tiles and export strips). Painting UI: `PT` / `PB`, `paintSync`, `#paintCv`
  over `#big`; [ ] size, X erase, Esc done. Erase is never remembered (left on, every stroke rubbed out nothing); keys used while
  painting stop there (X is also reject); one stroke or click gives the Flow shown (`paintStamps`); the red hides while a mask slider moves (`.judging`). Paste grade / copy to ticked drop brush masks (they only fit their own photo).
- Getting started (`#guideBox`, `guideOpen` / `guideClose`, z 26): the workflow in six steps (Import → Library → Cull → Grade → Essays → Publish), each with
  Take me there (`setTab`). Opens once on the first open (localStorage fls.guideSeen), then from ? → Getting started (`#keysGuide`), Help › Getting Started
  (Swift `gettingStarted` → `window.guideOpen()`) and ⌘K. Keys are swallowed while it's open (window capture). No Claude features in it (Andrew's choice:
  keep it simple for friends). An empty Library (no folders, `L.noRoots`) shows links to Import / ⚙ Settings → Add folder / the guide. e2e tests set
  fls.guideSeen with add_init_script, except every_tab, which checks the first-open guide.
- One notice area: every message goes to `#notice` (top centre; `notifyFrom` / `notify` / `noteAlert`, `status()` is a thin wrapper), kept in the 🔔 history
  (`NOTE.hist`). The old message elements (`NOTE_SINKS`: lbNote, esNote, cuStartMsg, brMsg, aeMsg, setBackupMsg, esPdfMsg, aiGradeNote, pbSaved, status) are
  sinks: `$(id)` installs a textContent / innerHTML setter on them that notifies instead, so old code works unchanged (HTML with buttons works too; buttons
  stay until dismissed). Messages ending in … stay until replaced or cleared (""); others fade after ~5 s + 45 ms per character (errors 12 s). `alert()` is gone:
  use `noteAlert`. New messages: call `status(text, isError)`; don't add new note elements.
- Library shows day headers (`lbDayHead`: "Sun, 1 Nov 2026 · Shoot name") in the plain, unsearched list only. Grade has a B&W preview toggle (W key / `#zBW`, `gradeBW`; CSS filter on the viewer, never saved).
  Grade's photo list (`.thumb`) and Cull's strip (`.cuTile`) share one look: 2 px border, green pick / red reject (`/api/state` `marks` ← `edits.marked_names`), accent outline for the current photo, small dark corner chips.
- Drag out (Mac app only, `DRAG` in the page + `DragWebView` / `FileDragSource` in `FilmLookStudio.swift`): the page posts `{drag: [{url, name}]}` once a press on a Library cell / Grade thumb moves 10 px; the app starts a file-promise
  drag and downloads each JPG from `/api/library/dragfile/{id}` or `/api/dragfile?name=` when dropped. `library/dragout.py` makes a COPY (exported JPG, else the graded photo, 4000 px, cached a day in LIBRARY_DIR/drag): never offer an original, Finder moves on same-disk drops.
- Recent work (`library/recent.py`, `/api/library/recent?days=`): photos whose grade / crop `updated_at` or exported JPG mtime is within `days`, newest first,
  with `worked_at` + `worked` [exported, graded, cropped]. Library Show: Recently graded (`runRecent`, 30 days, "Today" / "Yesterday" / date headers, a
  "Graded 17:26" tag per cell) and the Recent work shelf (`#lbShelf`, `lbShelfLoad`, last 7 days, newest 40) over the plain All shoots list only (no shoot,
  search or filter); a shelf photo opens the Recently graded view large (`lbRecentOpen`); ▾ folds it (fls.shelfFold).
- Essay slideshow (`#esShow` ▶ Slideshow, double-click a card = start there; `ssOpen`/`ssShow`, `#ssView` outside `#essayView`):
  title card → photos in saved order (crossfade, 3/5/8/12 s or click, Titles = photo titles) → end card. Slides from
  `/api/essays/{id}/slide/{photo}` = `essay_out.slide`: graded JPG resized, else `engine.render_region` (Grade's fast large render,
  ~4 s) at 2560 px; cached in LIBRARY_DIR/views/slides keyed on source mtime + grade/look + crop. `slides/warm?start=` prepares
  the rest in the background. No countdown bar (he found it stressful). Full screen is requested but not awaited (some WebViews never answer); keys are captured while on.
- Tags = his own keywords ("Sultan Mosque"), `library/tags.py`, table `photo_tags` (case-insensitive, first spelling kept; library DB only, never
  written to photo files). Grid shows every tag as its own label (Display → Show tags on photos, fls.tagsShow). Library: select + T or Tag… (`#tagBox`, `tagOpen(ids, label, done)`), viewer panel tag field (T focuses it), sidebar
  Tags list = filter (several = all of them; Untagged; Edit → ✎ rename/merge, ✕ remove). Typing a tag in search = exactly the photos with it
  (`tags.find_in`; extra words only order them, all count as clear matches). Cull: T tags the frame, Shift+T the whole group. A tag filter flows
  into Make an essay / Publish via the view (`_view_ids`). Grade: 🏷 button in the zoom bar (`#gTag`, shows the photo's tags) or K
  (T is tick there); this photo, or all ticked when it's ticked (`gradeTag`, names → ids via /api/photo_id). Sidecar XMP/ON1 keywords are NOT imported (only 4 in his library).
- Import tab (first tab; `library/importer.py`, `/api/import/*`, page `IM` / `imOpen` / `imPlan` / `imDraw`): cards = any /Volumes/* with DCIM
  (polled every 3 s on the tab; elsewhere every 8 s lights the tab + one notice). `plan()` reads the card with exiftool (DateTimeOriginal +
  SubSec, else CreationDate; videos never CreateDate (UTC) → the card's file time), groups RAW+JPG by folder+stem, sorts by time, names from
  templates ({YYYY} {YY} {MM} {DD} {hh} {mm} {ss} {name} {shoot} {camera} {n}; default {YY}-{MM}-{DD}-{hh}-{mm}-{ss}, his own), a taken name
  (this import or on disk) → -02, -03…; folder "{YYYY} {MM} {DD} {shoot}" per day under Into (auto = the library root named for that year,
  `year_root`, else "2027 Photography" beside the latest). Already imported = same name + size there, or same size + quick hash anywhere in
  the library. Copy: `.name.wen-part` → blake2b of the card bytes vs read-back → copystat → os.link (never replaces) → unlink temp; card
  untouched. Afterwards the folders join the Library (`add_to_library`, adds the parent as a root if needed) and get scanned; then Open in
  Library / Cull this shoot / ⏏ Eject (diskutil). Videos are copied but not in the Library (MEDIA_KINDS has no video). Pairing: a numbered
  name (`pairing._own_shot`, -NN) is its own photo unless times are identical and an editor wrote it (checked: no change to his library).
- Grade ticking (`tickThumb(name, on, range)`): the checkbox, ⌘-click a photo or T ticks; Shift-click ticks every photo shown between the last one ticked
  (`S.lastTick`) and this one. Export → Copy grade + export ticked (`#copyExport`) = `/api/grade/copy` onto the ticked others, then `exportNames(ticked, own=true)`.
- Library cells: the ✓ ✕ ↺ and star buttons on a photo that is part of a multi-selection mark the whole selection (same as the P / X / U / 0–5 keys; `group()` in `cell()`), with a "Marked n photos" notice; on an unselected photo they mark just that one.
- Keys are the same across tabs: P / X / U / 1–5 mark in Library, Cull and Grade (Grade: `gradeMark` → `POST /api/mark_file`; 0 stays Fit there), ← → previous / next (Grade: `gradeStep`, follows the strip filter),
  V = black & white preview (Library viewer `lbBW`, Cull `cuBW`, Grade `gradeBW`), Z zoom, ? shortcuts. ⌘K = go anywhere (`goOpen`: tabs, commands, Library views, shoots from `#lbWhere`, essays, culls).
- Essays → Arrange → Pairs: Side by side (`esSideBySide`, returns false when nothing could move; says so when they already face) switches to Spreads and outlines the two pages (`esFlash(ids, view)`; the outline lives in `ES.flash` and `esFlashMarks` re-applies it after every `esRender`, because `esTransitions` redraws when the spread notes arrive). Clicking a pair's photos outlines them in the current view.
- Brief "Let the app decide" (`#brAuto` in Make an essay, `#ebAuto` in the essay's Brief; brief `auto: true`): `essay.choose` keeps adding the best next photo while its gain (`_score` − only the part of the likeness penalty above 0.5) is ≥ AUTO_BAR 0, at least AUTO_MIN 8 and at most AUTO_MAX 20 (locked count). The note says why it stopped; the saved brief keeps auto + the count chosen. Tuned on his essays (Dec 2026): 13 / 11 / 11 vs his 15 / 12 / 13; Fire Dragon (90-photo pool) hits 20.
- **Publish tab (stage 5, Dec 2026, branch `redesign`; replaced the Finish window and the single-frame box):** `#pubView`, state `PV`
  (never ES: an essay can be open in Essays and another here). List `#pvNav`, cards `#pvMain` (`pvDraw`, `pvCard`, `pvRow`), details of the chosen
  item `#pvSide` (`pvSide`; `PV.kind` = web | export | book | contact). What waits is stored, not sent: `essays.source.publish_ready`
  (time = sent here, False = taken off, missing = never / went on as a draft; `publish.set_ready`) and table `publish_frames` (caption, alt,
  position, strip_gps, `live_at` + `media_id` once on the page). Routes /api/publish/queue, /frames, /live. `pvLive` asks the website
  (reads only: `post_states`, `frames_on_page`) which drafts are published and which frames are still on the page, so nothing is called live
  or waiting on a guess; unanswered = "Sent to your website earlier". Ways in: Essays `#esExport` (`pvShowEssay`), Library `#lbPublish` /
  `#lbSingle` (several photos), large photo, Grade ⋯, Essays right-click, `#pvAdd` (Library with a bar, `L.addTo = {frames: true}`): `pvShowFrames`.
  A gold button only ever makes a draft or a file; red `button.live` = public at once, asked with `grAsk({live: true})` (Return never says yes).
  Uploading an essay again makes ANOTHER draft (there is no update in place; the button and question say so). Details save as you type;
  `PV.flush()` saves what is pending before anything replaces the panel. Jobs: `PV.jobs["web:12"]` etc. (`pvJob`, `pvJobTick`).
- **Essays, new design (stage 4, Dec 2026, branch `redesign`; wins over the older Essays notes below where they differ):** bar `#esTop.modeBar`
  (name = menu `#esMenu` with rename, delete, list; views; undo/redo; Add photos…; Notes; Play; ⋯ via `popMenuAt`; Send to Publish `#esExport`). `ES.view` = table | wall | spreads.
  Table: `#ltTable` (piles) over the essay as a row (`#esBoard`, height by dragging `#ltGrip`, fls.ltRow). Wall / Spreads: the essay fills the window, the table is a
  drawer below (`LT.drawer`, `#ltChips` pick the pile). `#ltSize` sizes the main thing in each view (fls.ltSize.<view>).
  Piles = `ES.piles` [{name, ids}] in essays.source.piles, saved with /order, part of undo; -1 = Unsorted; a print keeps its pile while it is in the essay.
  `[data-pile]` = drop targets. Table multi-select = `LT.multi`; dragging one of them takes all. Photos taken out always stay on the table
  (`essay.put_on_table` → source.extra); `essay.essay_pool` = source + extra + piles.
  Links between photos: `LINKS` / `ltLink` (● strong ○ fine ▲ abrupt ◆ almost the same), click = Fill the gap. Spreads: `ltSpreads` keeps the book's page order;
  a pair that opens the essay leaves page 1 blank (no spread is drawn for it). While dragging there the pages stay put, only the mark moves (`ltSpreadMark`).
  Notes: `#esInsp` (`esNotesShow(on, auto)`; auto = opened for one job, closes with it) holds `#esNotes`, or `#esPanel` (`esPanel(which)`: check, ai, pairs, fill, replace).
  Add photos… = `L.addTo` + `#lbAddBar` in the Library → POST /add where:"table". Keys: C pair, T tag, Return title, L, R, G, Space, ← →, Delete.
  Dropped: Strip view, bench panel, "From a tag" sidebar. Questions use `grAsk` (now at body level). Tests: `test_essays_screen`; every browser test has its own library.
- Essays light table (older notes; Dec 2026, Stage 1 of the redesign; mock-ups in "../essay mock-ups/"): Strip / Wall show the essay as prints
  (`ltRender`, `.ltPrint`, `#esBoard` inside `#esZone`) with joints between them (gold strong rhyme, grey ok, orange abrupt, red
  near-duplicate; click = Fill the gap there; hover title names the kind) and the rhythm bar `#ltRibbon` (key `#ltKey` also explains the joint dots and the
  orange corner dot `.fl` = weaker frame: AI said cut or z < −1.2, its title says which) (height = shot size, colour = accent, fill lightness +
  outline = light). Below, `#ltTable` = every other photo of the essay's pool (replaces the Bench tab, which stays reachable only by
  code). Pointer-event drag on window listeners (`ltStartDrag` / `ltOnMove` / `ltOnUp`; gold insert line + `#ltHint`), FLIP glide
  (`ltFlip`). Titles are typed on the print's border (`ltEditTitle`; Tab / Shift+Tab next / previous, T key), saved via /order titles.
  The guide in `#esInsp` (`ltRenderGuide`, Selected print, Ideas, AI editor's overall note) is worked out in the page from
  `GET /api/essays/{id}/table` (`essay.table`: per photo scale/accent/bright/busy/z/opener, all-pairs T score + reason and sim;
  cached per essay + pool; first call ~15–35 s, measured once per server run). Keys: Space big view (`#ltBig`, `ltOpenBig`: an essay print with its neighbours; a table print alone, larger, ← → through the table in its shown order (`ltTableShown`), Return adds it; the thumbnail is swapped for the full slide once loaded; `essay_out.slide` makes slides for table photos too, via `plan_photos`),
  ← → move, Delete out, Enter add where it fits, L lock, Esc. Undo / Redo (⇧⌘Z, `ES.redo`). The bottom tools panel starts
  folded (`ES.shut`, `esPanelShut`); clicking its open tab again folds it.
  Pairs (Stage 2): `essay_items.paired` = clipped to the NEXT photo (column added in `db.connect` for older libraries);
  `essay.clean_pairs` (never the last, never a chain of three), `pair_units`, `keep_pairs` (Arrange/`sequence` keeps them
  together); `set_order(paired=None)` keeps a pair only while its two photos are still adjacent; versions save it. Page:
  `pairWith` on the first photo, `ltNormalise` (in `esRender` / `esSaveNow`) keeps partners together; `.ltPair` with a 📎
  handle (drag = move both, click = unclip); dropping a print on the outer ~22% of another print clips (`ltClipTarget`, gold
  edge `clipL/clipR`); dragging one print of a pair away unclips it. Clip → `/api/pairs/mark` good, unclip with both still in
  → bad (`ltMarkPairs`; undo/redo forget instead). Table tags "📎 pairs with N" (`ltPairIdeas` from `/table` `pairs` =
  `essay.rank_pairs` over the pool, per_photo 3) and "fits N → N+1". Book PDF: a pair's first photo goes on an even (left)
  page, a blank page before it if needed (heroes skip pairs); Spreads view does the same. Slideshow: a pair = one slide
  (`/slide/{a}?pair={b}` → `essay_out.pair_slide`). Right-click menu `#ltMenu` (`ltMenu`): Title (Return), neighbours
  (Space), replacement (R), pair/unclip (C), lock (L), Open in Grade (G, `ltGrade`), back to the table (⌫). The website
  story doesn't know about pairs (the theme lays out its own rows; changing that means editing the live theme: ask first).
  ⋯ (`#esMoreMenu`) → `#esSet` (`esSetOpen`:
  look + versions, arrange style, brief; moved out of `#esInsp`, same ids); `esPanel("brief")` opens it. Esc closes either;
  `setTab` closes them; light-table keys are off while they're open.

- Drawn masks follow crop changes: brush masks carry `geom` (the crop they were painted under; `recipes._mask_entry` keeps it) and `masks._brush_remapped` traces each pixel
  through `geometry.frame_to_source` / `source_to_frame`; `/api/brush/{id}.png?name=&g=` shows it on the current crop. Gradients are moved on crop save (`refitMasks` → `/api/masks/refit` → `masks.refit`).
- Cull frames per page (`cuPage` / `cuSlots`, never more than two rows: `CU_ROWS`, Review picks too): a group that fits at a readable size (long side ≥ 360 px,
  short ≥ 230) shows whole; bigger ones page with at least 4 a page, the most frames that still fill the screen within 10% of the best (full 4 × 2 / 5 × 2 grids).
  Every page full but the last, which keeps the full pages' grid (`CU.slots`, fixed column / row tracks in `cuFit`) so frames keep their size and place. Never a scrolling row.
- Crop → Transform: Vertical / Horizontal perspective (−100…100) = geometry `perspective` {v, h}, applied after the 90° turns and before the fine
  rotation (`geometry._persp`, `persp_inverse` / `persp_forward`, PERSP_K = 0.004; the page's `inImage` / `perspAB` copy the formula — keep them identical).
  `apply`, `valid` / `max_crop`, the mask point mapping and the crop screen's `crop=turn` render all include it; areas outside the warped photo render black.
  Auto vertical (`#crAutoV` → `/api/auto_perspective`): `straighten.keystone` fits lean = tilt + k·offset on the turned photo, `vertical_slider` turns k into
  the Vertical value (k = −degrees(a)·w/long), then one check on the corrected photo nudges it; sets Vertical + the fine angle, keeps Horizontal. Not sure
  (left alone) when the lines are few / bunched in the middle, the value is beyond ±100, or the check finds the lines didn't straighten (shot straight up).
- "Edited since export" (stale): `search._STALE` = exported (p.graded) and the newest grade / crop `updated_at` is later than the newest exported JPG's mtime.
  `put_grade` / `put` only move `updated_at` when the grade / crop really changes. Shown as the amber G↻ badge + Graded filter "Edited since export" in the
  Library, "re-export" chip + filter in Grade (`/api/state` `stale`, `edits.stale_names`), counted as to-do by Grade picks, and warned about in Essays → Output →
  JPG folder (`essay_out.plan` item `stale`, button opens them in Grade).
  Small graded JPGs: `essay.export_row` (= the export an essay uses: newest ≥40% of the biggest's size, as `full_export`, so a newer -IG copy
  never wins), `small_sources` / plan item `small` + `px` (long side < `SMALL_PX` 1600, from EXIF): red "880 px" tag on the print (`.lowres`),
  Selected print + guide line, Finish ready-check line. Dec 2026: "Looking at you" (25-08-09-13-15-03) only had an 880 px -IG export.
  Content beats time: `server._settle` (after /api/grade, /api/grade/copy, /api/edit; answer `stale`) compares the current grade + crop with the newest
  full-size export's `.recipe.json` (`exported.matches`); equal → `edits.settle_to_export` dates grade / crop 1 s before the JPG (not stale); a reset to
  plain on an exported photo keeps a plain grades row (`keep_plain_grade`) so it still counts as changed. Exports now save `grade` {look, adjust} in the
  sidecar; Grade's ↩ Back to exported version (`#grBack`, `grBack`, shown only while out of date, one undo step) uses `/api/export_grade` →
  `exported.grade_of` (older sidecars: sliders worked out backwards, `_invert`, used only if they rebuild the recipe exactly; 154 of his 250 did).
  A JPG with no sidecar (made in ON1 etc.) can't be compared: it is up to date exactly when nothing is set here (plain grade, no crop); `/api/export_grade`
  then answers a plain grade + no crop with `outside: true` and the page asks before clearing.
- Per-photo picture URLs (`/api/library/thumb`, `/api/browse/thumb|graded`, `/api/cull/view`, `/api/essays/thumb`) send `Cache-Control: no-cache` (`_RECHECK`):
  their content changes under the same address after a re-export or re-crop. Don't give them a long max-age again (the window kept old exports for a day).
  no-cache isn't enough: an open page reuses a picture it already showed under the same address. Library graded pictures carry `&e=${r.gv}` (newest
  export's mtime, `search._shape`), essay thumbs `?v=${PICV}`; `exportsSeen()` waits for the scan after an export, bumps PICV and refreshes the Library.
  100% zoom, book PDF and slideshow use `essay.full_export` (newest export at least 40% of the biggest one's size, so not the -IG copy; never just the biggest).
- Grade ← Library goes back to the photo you were grading (`/api/photo_id` → `L.focusId`; `libRefresh` selects and centres it, or shows it in the big viewer if that was open).
  The Library's scroll is saved on leaving (`L.scroll`; a hidden panel loses scrollTop). Grade's top bar shows the current file name (`#curName`).
