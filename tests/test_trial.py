"""Trial mode refuses everything that writes outside its own library copy, at the door and inside each function."""
import re

import pytest
from fastapi.testclient import TestClient

from filmlook import appsettings, claude_ai, engine, lut, publish, server, trial
from filmlook.library import dragout, essay_out, importer


# Every action the server has that changes something, and that the trial may do: it only writes to the trial's own
# library copy (or nothing). A new action must be put here or in trial.BLOCKED on purpose.
ALLOWED = set("""folder brush masks/refit grade_ai warm warm_full edit/copy-ratio grade open_recipe grade/copy edit looks
reference library/roots library/roots/{} library/scan library/pause import/plan import/stop tags/photos tags/add
tags/remove tags/rename tags/delete library/open/{} library/mark/{} mark_file library/folders/{} browse/reveal
browse/recheck browse/forget_deleted/{} browse/forget_selected settings settings/clean publish/test essays/{}/publish publish/from_photos publish/queue/{} publish/frames publish/frames/{}
second/decide/{} cull/start cull/mark cull/done cull/session/{} cull/send library/grade cull/finish essays essays/brief
essays/count essays/{}/ai/review essays/{}/ai/alt essays/{}/ai/use essays/{} essays/{}/order essays/{}/add
essays/{}/suggest essays/{}/fix pairs/mark essays/{}/rechoose essays/{}/versions essays/{}/versions/{}/restore
essays/{}/versions/{} essays/{}/book_preview jobs/{}/cancel essays/reveal essays/open essays/{}/slides/warm quit""".split())


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(trial, "ON", True)


def test_every_changing_action_is_either_refused_or_known_to_be_safe(on):
    unknown = []
    for r in server.app.routes:
        for m in getattr(r, "methods", None) or ():
            if m in ("GET", "HEAD", "OPTIONS"):
                continue
            path = re.sub(r"\{\w+\}", "1", r.path)
            short = re.sub(r"\{\w+\}", "{}", r.path).removeprefix("/api/")
            if not trial.blocked(m, path) and short not in ALLOWED:
                unknown.append((m, r.path))
    assert not unknown, unknown


def test_the_door_refuses_with_a_plain_message(on):
    c = TestClient(server.app)
    for m, p in [("POST", "/api/export"), ("GET", "/api/lut"), ("GET", "/api/dragfile"), ("POST", "/api/import/start"),
                 ("POST", "/api/essays/3/upload"), ("POST", "/api/essays/3/book"), ("POST", "/api/essays/3/pdf"),
                 ("POST", "/api/essays/3/export"), ("POST", "/api/publish/single"), ("POST", "/api/publish/forget"),
                 ("POST", "/api/claude/forget"), ("POST", "/api/settings/backup")]:
        r = c.request(m, p, json={} if m == "POST" else None)
        assert r.status_code == 403 and "trial version" in r.json()["detail"], (m, p, r.status_code)


def test_the_functions_refuse_too(on, tmp_path):
    f = tmp_path / "x"
    for call in (lambda: engine.export(f, {}), lambda: lut.write_cube({}, f), lambda: importer.start(None, []),
                 lambda: importer._copy_checked(f, f), lambda: importer.eject(f), lambda: dragout.make(f, False, "x"),
                 lambda: essay_out.run_export(None, 1), lambda: appsettings.backup(None, f), lambda: publish.forget(),
                 lambda: publish.save_settings("a", "b"), lambda: publish._request("POST", "/x"),
                 lambda: publish.upload_single(None, 1), lambda: claude_ai.forget(), lambda: claude_ai.save_key("x")):
        with pytest.raises(PermissionError, match="trial version"):
            call()
    assert not list(tmp_path.iterdir())


def test_the_trial_will_not_open_the_everyday_library(on, tmp_path):
    with pytest.raises(SystemExit):
        trial.check_library(tmp_path, tmp_path)
    trial.check_library(tmp_path / "a", tmp_path)
