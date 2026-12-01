"""Entry point of the server inside the standalone Pyro Lab app (built by PyInstaller, see make_dmg.sh)."""
import multiprocessing
import os
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    import certifi                                   # secure connections (Claude, the search model download):
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())   # the bundled certificates, not Homebrew's
    from filmlook.cli import main
    sys.exit(main())
