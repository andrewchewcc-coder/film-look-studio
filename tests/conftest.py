"""Every test runs on a throwaway library, never Andrew's real one (~/Library/Application Support/Pyro Lab).
Set before any filmlook module is imported, so LIBRARY_DIR points here."""
import os
import tempfile

os.environ["FILMLOOK_LIBRARY"] = tempfile.mkdtemp(prefix="pyrolab-test-library-")
