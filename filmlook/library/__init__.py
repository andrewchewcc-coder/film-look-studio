"""The photo library: a searchable archive of your photo folders across drives.

Everything the library writes (database, thumbnails) lives on the Mac's internal disk
under LIBRARY_DIR. Photo folders on external drives are only ever read.
"""
import os
from pathlib import Path

from filmlook import APP_NAME, OLD_NAME, app_folder, trial

_SUPPORT = Path.home() / "Library" / "Application Support"
LIBRARY_DIR = (Path(os.environ["FILMLOOK_LIBRARY"]) if os.environ.get("FILMLOOK_LIBRARY")
               else app_folder(_SUPPORT / APP_NAME, _SUPPORT / OLD_NAME))
trial.check_library(LIBRARY_DIR, _SUPPORT / APP_NAME)
