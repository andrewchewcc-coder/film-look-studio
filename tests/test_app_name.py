"""Pyro Lab (formerly Film Look Studio): the version, finding the app's own folder, the Publish switch."""
import json
import subprocess
from pathlib import Path

import filmlook
from filmlook import app_folder

LAUNCH = Path(__file__).resolve().parent.parent / "mac-app" / "launch.sh"


def test_version_and_name():
    assert filmlook.APP_NAME == "Pyro Lab"
    assert filmlook.__version__.count(".") == 2


def test_loading_the_code_never_moves_a_folder(tmp_path):
    old, new = tmp_path / "Film Look Studio", tmp_path / "Pyro Lab"
    old.mkdir()
    assert app_folder(new, old) == old and old.exists() and not new.exists()
    new.mkdir()
    assert app_folder(new, old) == new and old.exists()
    assert app_folder(tmp_path / "x", tmp_path / "y") == tmp_path / "x"


def test_launcher_renames_the_old_library_once_and_keeps_it_whole(tmp_path):
    sup = tmp_path / "Library" / "Application Support"
    old = sup / "Film Look Studio"
    (old / "views").mkdir(parents=True)
    (old / "library.db").write_bytes(b"db")
    script = LAUNCH.read_text().split('case "$1" in')[0]          # only the helpers, not starting anything
    run = lambda: subprocess.run(["/bin/bash", "-c", script + '\nrename_old "$HOME/Library/Application Support/Pyro Lab" '
                                  '"$HOME/Library/Application Support/Film Look Studio"'],
                                 env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, check=True)
    run()
    new = sup / "Pyro Lab"
    assert (new / "library.db").read_bytes() == b"db" and (new / "views").is_dir() and not old.exists()
    old.mkdir()
    (old / "library.db").write_bytes(b"other")
    run()                                                           # both exist: nothing is touched
    assert (new / "library.db").read_bytes() == b"db" and (old / "library.db").read_bytes() == b"other"


def test_publish_hidden_unless_a_website_was_connected(tmp_path, monkeypatch):
    from filmlook import appsettings, publish
    monkeypatch.setattr(appsettings, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(publish, "SETTINGS", tmp_path / "publish.json")
    assert appsettings.load()["show_publish"] is False            # a friend's Mac
    (tmp_path / "publish.json").write_text(json.dumps({"site": "https://example.com", "user": "me"}))
    assert appsettings.load()["show_publish"] is True             # yours
    appsettings.save({"show_publish": False})
    assert appsettings.load()["show_publish"] is False            # your choice wins


def test_open_recipe_is_off_until_you_turn_it_on(tmp_path, monkeypatch):
    from filmlook import appsettings
    monkeypatch.setattr(appsettings, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(appsettings, "SETTINGS", tmp_path / "settings.json")
    assert appsettings.load()["show_recipe"] is False
    appsettings.save({"show_recipe": True})
    assert appsettings.load()["show_recipe"] is True
