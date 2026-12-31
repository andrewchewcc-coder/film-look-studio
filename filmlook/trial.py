"""Trial mode (FILMLOOK_TRIAL=1): a second copy of the app to try a new version in, beside the everyday one.

It works on its own copy of the library, and nothing it does may add, replace or remove a file outside that copy,
change the website, or touch a saved password. Refused twice: at the server's door (middleware in server.py, by
BLOCKED) and again inside each function that writes (guard()). mac-app/make_trial.sh builds it.
"""
import os
import re

ON = os.environ.get("FILMLOOK_TRIAL") == "1"
MESSAGE = "Switched off in the trial version: exporting, importing and the website only work in the everyday Pyro Lab."

BLOCKED = [(m, re.compile(p + r"/?$")) for m, p in (
    ("POST", r"/api/export"),
    ("GET", r"/api/lut"),
    ("GET", r"/api/dragfile"),
    ("POST", r"/api/import/(start|eject)"),
    ("POST", r"/api/essays/\d+/(export|book|pdf|upload)"),
    ("POST", r"/api/publish/(settings|single|forget)"),
    ("POST", r"/api/claude/(key|forget)"),
    ("POST", r"/api/settings/backup"),
)]


def blocked(method, path):
    method = "GET" if method == "HEAD" else method
    return ON and any(m == method and p.fullmatch(path) for m, p in BLOCKED)


def guard():
    if ON:
        raise PermissionError(MESSAGE)


def check_library(library_dir, real_dir):
    """The trial never opens the everyday library."""
    if ON and os.path.realpath(library_dir) == os.path.realpath(real_dir):
        raise SystemExit("The trial version needs its own copy of the library (FILMLOOK_LIBRARY).")
