"""Where crop / straighten edits and Grade-tab grades live: the library database on the internal disk.

Never written into or next to the photo. Keyed by drive (volume UUID) + path on that drive.
"""
import json
import threading
from pathlib import Path

from . import geometry

_local = threading.local()


def _con():
    from .library import db
    c = getattr(_local, "con", None)
    if c is None:
        c = _local.con = db.connect()
    return c


def _where(path, create=False):
    from .library import drives
    con = _con()
    if create:
        drive_id, _, rel = drives.ensure_drive(con, path)
        return con, drive_id, rel
    uuid, _, _, rel = drives.locate(path)
    row = con.execute("SELECT id FROM drives WHERE uuid=?", (uuid,)).fetchone()
    return con, (row[0] if row else None), rel


def get(path):
    """The stored edit for a photo file (normalised), or the default (untouched)."""
    try:
        con, drive_id, rel = _where(path)
    except (OSError, ValueError):
        return geometry.normalise(None)
    if drive_id is None:
        return geometry.normalise(None)
    row = con.execute("SELECT geometry FROM edits WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone()
    return geometry.normalise(json.loads(row[0]) if row else None)


def put(path, g):
    """Save an edit; an untouched edit removes the record. Returns the normalised edit."""
    g = geometry.normalise(g)
    con, drive_id, rel = _where(path, create=True)
    if geometry.is_identity(g):
        con.execute("DELETE FROM edits WHERE drive_id=? AND rel_path=?", (drive_id, rel))
    else:
        con.execute("""INSERT INTO edits (drive_id, rel_path, geometry, updated_at) VALUES (?, ?, ?, datetime('now'))
                       ON CONFLICT(drive_id, rel_path) DO UPDATE SET geometry=excluded.geometry,
                       updated_at=CASE WHEN geometry IS excluded.geometry THEN updated_at ELSE excluded.updated_at END""", (drive_id, rel, json.dumps(g)))
    con.commit()
    return g


def reset(path):
    return put(path, None)


# --- grades: the look and slider / curve adjustments you set in Grade, remembered per photo ---

ADJUST_DEFAULTS = {"strength": 1.0}


def is_plain(look, adjust):
    """No look and every adjustment at its default: nothing worth remembering."""
    if look not in (None, "", "neutral"):
        return False
    for k, v in (adjust or {}).items():
        if k == "curve":
            pts = [[round(float(x), 4), round(float(y), 4)] for x, y in (v or [])]
            if pts and pts != [[0.0, 0.0], [1.0, 1.0]]:
                return False
        elif k == "masks":
            if any(isinstance(m, dict) and any(abs(float(m.get(x) or 0)) > 1e-9
                                              for x in ("exposure", "contrast", "warmth", "saturation")) for m in v or []):
                return False
        elif k == "hsl":
            if any(abs(float(x or 0)) > 1e-9 for band in (v or {}).values() if isinstance(band, dict)
                   for x in band.values()):
                return False
        elif v not in (None, "") and abs(float(v) - ADJUST_DEFAULTS.get(k, 0.0)) > 1e-9:
            return False
    return True


def _file_keys(paths):
    """[(drive_id, rel_path, name)] for photo files (usually one folder): one drive lookup per
    folder, so a big folder stays quick."""
    from .library import drives
    con, out, drive_of, mount_of = _con(), [], {}, {}
    for p in (Path(x) for x in paths):
        try:
            rp = p.expanduser().resolve()
            if rp.parent not in mount_of:
                mount_of[rp.parent] = drives._mount_point(rp)
            mount = mount_of[rp.parent]
            if mount not in drive_of:
                uuid, _ = drives._volume_info(mount)
                row = con.execute("SELECT id FROM drives WHERE uuid=?", (uuid,)).fetchone()
                drive_of[mount] = row[0] if row else None
            if drive_of[mount] is not None:
                out.append((drive_of[mount], str(rp.relative_to(mount)), p.name))
        except (OSError, ValueError):
            continue
    return out


def edited_names(paths):
    """Names of these photo files that have a remembered Grade-tab grade."""
    keys, con, out = _file_keys(paths), _con(), []
    for d in {k[0] for k in keys}:
        saved = {r[0] for r in con.execute("SELECT rel_path FROM grades WHERE drive_id=?", (d,))}
        out += [n for dd, rel, n in keys if dd == d and rel in saved]
    return out


def marked_names(paths):
    """{file name: [flag ("pick" / "reject" / None), stars (0-5)]} for these photo files that have a mark
    (your marks from Cull / the Library / Grade)."""
    keys, con, out = _file_keys(paths), _con(), {}
    for d in {k[0] for k in keys}:
        flagged = {r[0]: [r[1] if r[1] in ("pick", "reject") else None, r[2] or 0] for r in con.execute(
            """SELECT f.rel_path, m.flag, m.rating FROM files f JOIN marks m ON m.photo_id = f.photo_id
               WHERE f.drive_id=? AND (m.flag IN ('pick', 'reject') OR m.rating > 0)""", (d,))}
        out.update({n: flagged[rel] for dd, rel, n in keys if dd == d and rel in flagged})
    return out


def stale_names(paths):
    """Names of these photo files exported once and graded / cropped again since: the JPG is out of date."""
    from .library.search import _STALE
    keys, con, out = _file_keys(paths), _con(), []
    for d in {k[0] for k in keys}:
        stale = {r[0] for r in con.execute(f"""SELECT f.rel_path FROM files f JOIN photos p ON p.id = f.photo_id
                                               WHERE f.drive_id=? AND {_STALE}""", (d,))}
        out += [n for dd, rel, n in keys if dd == d and rel in stale]
    return out


def exported_names(paths):
    """Names of these photo files whose photo has a graded (exported) JPG, per the library."""
    keys, con, out = _file_keys(paths), _con(), []
    for d in {k[0] for k in keys}:
        graded = {r[0] for r in con.execute("""SELECT f.rel_path FROM files f JOIN photos p ON p.id = f.photo_id
                                                WHERE f.drive_id=? AND p.graded=1""", (d,))}
        out += [n for dd, rel, n in keys if dd == d and rel in graded]
    return out


def settle_to_export(path, export_mtime):
    """Your grade and crop make the exported JPG exactly again: date them just before it, so the JPG
    counts as up to date (the "edited since export" check compares times)."""
    try:
        con, drive_id, rel = _where(path)
    except (OSError, ValueError):
        return
    if drive_id is None:
        return
    for table in ("grades", "edits"):
        con.execute(f"""UPDATE {table} SET updated_at = datetime(?, 'unixepoch')
                        WHERE drive_id=? AND rel_path=? AND CAST(strftime('%s', updated_at) AS REAL) > ?""",
                    (int(export_mtime) - 1, drive_id, rel, export_mtime - 1))
    con.commit()


def keep_plain_grade(path):
    """Remember a plain grade (normally not stored) for a photo whose JPG was made differently, dated now, so
    the JPG counts as out of date."""
    con, drive_id, rel = _where(path, create=True)
    con.execute("""INSERT INTO grades (drive_id, rel_path, look, adjust, updated_at) VALUES (?, ?, 'neutral', '{}', datetime('now'))
                   ON CONFLICT(drive_id, rel_path) DO UPDATE SET updated_at=datetime('now')""", (drive_id, rel))
    con.commit()


def get_grade(path):
    """{"look", "adjust"} saved for this photo file, or None."""
    try:
        con, drive_id, rel = _where(path)
    except (OSError, ValueError):
        return None
    if drive_id is None:
        return None
    row = con.execute("SELECT look, adjust FROM grades WHERE drive_id=? AND rel_path=?", (drive_id, rel)).fetchone()
    return {"look": row[0], "adjust": json.loads(row[1])} if row else None


def put_grade(path, look, adjust):
    """Remember this photo's grade; a plain one (no look, nothing moved) removes the record."""
    con, drive_id, rel = _where(path, create=True)
    if is_plain(look, adjust):
        con.execute("DELETE FROM grades WHERE drive_id=? AND rel_path=?", (drive_id, rel))
    else:
        con.execute("""INSERT INTO grades (drive_id, rel_path, look, adjust, updated_at) VALUES (?, ?, ?, ?, datetime('now'))
                       ON CONFLICT(drive_id, rel_path) DO UPDATE SET look=excluded.look, adjust=excluded.adjust,
                       updated_at=CASE WHEN look IS excluded.look AND adjust IS excluded.adjust THEN updated_at
                                       ELSE excluded.updated_at END""", (drive_id, rel, look or "neutral", json.dumps(adjust or {})))
    con.commit()
    return get_grade(path)
