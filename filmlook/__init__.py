"""Pyro Lab (formerly Film Look Studio): film looks, library, culling and essays for your photos."""
from pathlib import Path

APP_NAME = "Pyro Lab"
__version__ = "0.1.2"
OLD_NAME = "Film Look Studio"


def app_folder(new, old):
    """The app's own folder (library, essay output): the new name, or the old one if only that exists.

    Never renames anything itself: just loading this code (tests, packaging, scripts) must not move
    a library a running app is using. The app's launcher (mac-app/launch.sh) does the one-time
    rename before it starts the server, when nothing is running."""
    new, old = Path(new), Path(old)
    return old if not new.exists() and old.is_dir() else new
