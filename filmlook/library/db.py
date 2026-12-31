"""SQLite schema for the library.

A *photo* is one picture, however many files it has: the RAW original, "copy" duplicates,
exported JPGs and the same file on another drive are all *files* linked to one photo.
Later features (scores, picks, crops, tags, sequences) hang off `photos.id`.

Paths are stored relative to their drive, and drives are identified by volume UUID, so
a renamed or unplugged drive keeps its photos.
"""
import sqlite3

from . import LIBRARY_DIR

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS drives (
    id        INTEGER PRIMARY KEY,
    uuid      TEXT NOT NULL UNIQUE,
    name      TEXT NOT NULL,
    mount     TEXT,                 -- last known mount point, e.g. /Volumes/Extreme SSD
    last_seen TEXT
);

-- Folders you chose to include; each is scanned recursively.
CREATE TABLE IF NOT EXISTS roots (
    id       INTEGER PRIMARY KEY,
    drive_id INTEGER NOT NULL REFERENCES drives(id),
    rel_path TEXT NOT NULL,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (drive_id, rel_path)
);

-- Every folder that holds photos (one per shoot, plus graded/ subfolders).
CREATE TABLE IF NOT EXISTS folders (
    id        INTEGER PRIMARY KEY,
    drive_id  INTEGER NOT NULL REFERENCES drives(id),
    rel_path  TEXT NOT NULL,
    category  TEXT,                 -- your override: street / travel / portrait / misc
    UNIQUE (drive_id, rel_path)
);

CREATE TABLE IF NOT EXISTS photos (
    id              INTEGER PRIMARY KEY,
    primary_file_id INTEGER NOT NULL UNIQUE,   -- the RAW, or the JPG when there is no RAW
    folder_id       INTEGER NOT NULL REFERENCES folders(id),
    capture_time    TEXT,                      -- local time, ISO 8601
    camera          TEXT,
    lens            TEXT,
    focal_length    REAL,
    aperture        REAL,
    shutter         REAL,                      -- seconds
    iso             INTEGER,
    gps_lat         REAL,
    gps_lon         REAL,
    width           INTEGER,
    height          INTEGER,
    rating          INTEGER,                   -- from ON1 / XMP sidecars, read only
    flag            INTEGER,
    graded          INTEGER NOT NULL DEFAULT 0, -- has an exported JPG
    category        TEXT,                      -- from the image model
    category_score  REAL,
    thumb           TEXT                       -- file name under LIBRARY_DIR/thumbs
);
CREATE INDEX IF NOT EXISTS photos_time ON photos(capture_time);
CREATE INDEX IF NOT EXISTS photos_folder ON photos(folder_id);

CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY,
    drive_id     INTEGER NOT NULL REFERENCES drives(id),
    folder_id    INTEGER NOT NULL REFERENCES folders(id),
    rel_path     TEXT NOT NULL,
    kind         TEXT NOT NULL,         -- raw / jpg / onphoto
    role         TEXT,                  -- original / copy / export / camera (the camera's own JPG) / duplicate
    photo_id     INTEGER REFERENCES photos(id),
    size         INTEGER NOT NULL,
    mtime        REAL NOT NULL,
    quick_hash   TEXT,                  -- size + sampled blocks; full hash only on collision
    full_hash    TEXT,
    capture_time TEXT,
    exif         TEXT,                  -- JSON of the fields we read
    missing      INTEGER NOT NULL DEFAULT 0,  -- gone from an online drive
    scanned_at   TEXT,
    UNIQUE (drive_id, rel_path)
);
CREATE INDEX IF NOT EXISTS files_photo ON files(photo_id);
CREATE INDEX IF NOT EXISTS files_folder ON files(folder_id);
CREATE INDEX IF NOT EXISTS files_qhash ON files(quick_hash);

-- ON1 (.on1) and XMP sidecars. Read only: we never write these files.
CREATE TABLE IF NOT EXISTS sidecars (
    id       INTEGER PRIMARY KEY,
    drive_id INTEGER NOT NULL REFERENCES drives(id),
    folder_id INTEGER NOT NULL REFERENCES folders(id),
    rel_path TEXT NOT NULL,
    kind     TEXT NOT NULL,             -- on1 / xmp
    target   TEXT,                      -- file name it describes
    size     INTEGER NOT NULL,
    mtime    REAL NOT NULL,
    rating   INTEGER,
    flag     INTEGER,
    keywords TEXT,                      -- JSON list
    UNIQUE (drive_id, rel_path)
);

-- Second-look finder: technical check from the embedded preview, and burst groups.
CREATE TABLE IF NOT EXISTS quality (
    photo_id    INTEGER PRIMARY KEY REFERENCES photos(id),
    source      TEXT NOT NULL,          -- primary file's quick hash it was measured from
    sharpness   REAL,                   -- 0 blurred .. ~1 crisp, in the sharpest area
    motion      REAL,                   -- direction of remaining detail (motion blur)
    mean_lum    REAL,
    dark_frac   REAL,
    bright_frac REAL,
    verdict     TEXT,                   -- ok / blurry / motion / too_dark / too_bright
    burst_id    INTEGER,                -- photos sharing a burst share this id
    measured_at TEXT
);
CREATE INDEX IF NOT EXISTS quality_burst ON quality(burst_id);

-- Your keep / dismiss decisions (later steps, e.g. culling, learn from these).
CREATE TABLE IF NOT EXISTS picks (
    photo_id   INTEGER PRIMARY KEY REFERENCES photos(id),
    decision   TEXT NOT NULL,           -- keep / dismiss
    source     TEXT,                    -- where it was decided, e.g. second-look
    decided_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Crop / straighten edits (non-destructive), keyed by the source file so they work for any
-- folder opened in Grade, in the library or not. `geometry` is filmlook.geometry's JSON.
-- Your Grade-tab work per photo file (look + slider/curve adjustments), like `edits` for crops.
CREATE TABLE IF NOT EXISTS grades (
    id         INTEGER PRIMARY KEY,
    drive_id   INTEGER NOT NULL REFERENCES drives(id),
    rel_path   TEXT NOT NULL,
    look       TEXT NOT NULL,
    adjust     TEXT NOT NULL,          -- JSON, as the Grade tab sends it
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (drive_id, rel_path)
);
CREATE TABLE IF NOT EXISTS edits (
    id         INTEGER PRIMARY KEY,
    drive_id   INTEGER NOT NULL REFERENCES drives(id),
    rel_path   TEXT NOT NULL,
    geometry   TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (drive_id, rel_path)
);

-- Culling: what's in each frame (Apple Vision) and the street-photography features from it.
CREATE TABLE IF NOT EXISTS scene (
    photo_id    INTEGER PRIMARY KEY REFERENCES photos(id),
    source      TEXT NOT NULL,          -- primary file's quick hash it was measured from
    analysis    TEXT NOT NULL,          -- people / faces / poses / subjects (JSON)
    features    TEXT NOT NULL,          -- focus, face, gesture, edges, separation, exposure (JSON)
    measured_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Culling sessions: what was culled, the groups shown, and every decision you made.
CREATE TABLE IF NOT EXISTS cull_sessions (
    id          INTEGER PRIMARY KEY,
    label       TEXT NOT NULL,
    scope       TEXT NOT NULL,          -- JSON: folder / dates / new-since, categories
    weights     TEXT NOT NULL,          -- ranking weights used (JSON)
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS cull_groups (
    session_id  INTEGER NOT NULL REFERENCES cull_sessions(id),
    idx         INTEGER NOT NULL,
    photo_ids   TEXT NOT NULL,          -- JSON list, shooting order
    suggested   INTEGER,                -- the app's suggested pick
    order_ids   TEXT,                   -- JSON list, app's ranking best first
    unsure      INTEGER NOT NULL DEFAULT 0,
    reasons     TEXT,                   -- JSON list
    done        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, idx)
);
-- Your current marks per photo (the archive filters use these). Rejects are only a flag.
CREATE TABLE IF NOT EXISTS marks (
    photo_id   INTEGER PRIMARY KEY REFERENCES photos(id),
    flag       TEXT,                    -- pick / reject / NULL
    rating     INTEGER,                 -- your 1-5 stars (ON1's stay separate in photos.rating)
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Every decision, in order (for learning and agreement rates).
CREATE TABLE IF NOT EXISTS cull_log (
    id         INTEGER PRIMARY KEY,
    session_id INTEGER,
    group_idx  INTEGER,
    photo_id   INTEGER NOT NULL,
    action     TEXT NOT NULL,           -- pick / reject / unmark / rate
    value      INTEGER,
    suggested  INTEGER,                 -- the group's suggested pick at the time
    at         TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Photo essays (zines, sequences): ordered photos, versions, and your pair decisions.
CREATE TABLE IF NOT EXISTS essays (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    look       TEXT NOT NULL DEFAULT 'leica-m9',  -- for photos with no graded JPG yet (export)
    target     INTEGER,                           -- target length, e.g. 20
    source     TEXT,                              -- JSON: how it was started
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS essay_items (
    essay_id INTEGER NOT NULL REFERENCES essays(id),
    photo_id INTEGER NOT NULL REFERENCES photos(id),
    pos      INTEGER NOT NULL,
    locked   INTEGER NOT NULL DEFAULT 0,
    title    TEXT,
    paired   INTEGER NOT NULL DEFAULT 0,             -- 1 = clipped to the next photo as a pair (side by side)
    PRIMARY KEY (essay_id, photo_id)
);
CREATE TABLE IF NOT EXISTS essay_versions (
    id         INTEGER PRIMARY KEY,
    essay_id   INTEGER NOT NULL REFERENCES essays(id),
    name       TEXT NOT NULL,
    items      TEXT NOT NULL,                     -- JSON [{photo_id, locked, title}] in order
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Photos waiting for (live_at empty) or put on the website's Single frames page.
CREATE TABLE IF NOT EXISTS publish_frames (
    photo_id  INTEGER PRIMARY KEY REFERENCES photos(id),
    caption   TEXT NOT NULL DEFAULT '',
    alt       TEXT NOT NULL DEFAULT '',
    position  TEXT NOT NULL DEFAULT 'end',        -- start / end of the page
    strip_gps INTEGER NOT NULL DEFAULT 1,
    added_at  TEXT NOT NULL,
    live_at   TEXT,
    link      TEXT,
    media_id  INTEGER                             -- its picture in the website's Media Library
);
CREATE TABLE IF NOT EXISTS pair_marks (
    a          INTEGER NOT NULL,                  -- photo ids, a < b
    b          INTEGER NOT NULL,
    verdict    TEXT NOT NULL,                     -- good / bad
    rhyme      TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (a, b)
);
-- Rhyme features measured on the image an essay shows (graded JPG, else RAW preview + crop).
CREATE TABLE IF NOT EXISTS essay_features (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id),
    source   TEXT NOT NULL,                       -- which image/version they were measured on
    thumb    TEXT,                                -- that image as a thumbnail (internal disk)
    features TEXT NOT NULL,                       -- JSON
    vector   BLOB                                 -- whole-photo SigLIP embedding of that image
);

-- Colour shares per photo (library thumbnail), for colour words in search.
CREATE TABLE IF NOT EXISTS photo_colours (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id),
    thumb    TEXT NOT NULL,
    shares   TEXT NOT NULL                -- JSON {red, orange, ..., chroma}
);
-- Your own keywords (see library/tags.py). Only here: never written to photo files.
CREATE TABLE IF NOT EXISTS photo_tags (
    photo_id INTEGER NOT NULL REFERENCES photos(id),
    tag      TEXT NOT NULL COLLATE NOCASE,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (photo_id, tag)
);
CREATE INDEX IF NOT EXISTS photo_tags_tag ON photo_tags(tag);
CREATE TABLE IF NOT EXISTS embeddings (
    photo_id INTEGER PRIMARY KEY REFERENCES photos(id),
    model    TEXT NOT NULL,
    thumb    TEXT NOT NULL,             -- thumbnail it was computed from
    vector   BLOB NOT NULL              -- float16, L2-normalised
);
"""


def connect(path=None):
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path or LIBRARY_DIR / "library.db", timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")    # safe to stop at any moment
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    if "paired" not in {r[1] for r in con.execute("PRAGMA table_info(essay_items)")}:   # libraries from before Dec 2026
        con.execute("ALTER TABLE essay_items ADD COLUMN paired INTEGER NOT NULL DEFAULT 0")
    con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    con.commit()
    return con
