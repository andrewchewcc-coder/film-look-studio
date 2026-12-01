# PyInstaller recipe for the server inside the standalone Pyro Lab app. Built by mac-app/make_dmg.sh.
from PyInstaller.utils.hooks import collect_all, collect_submodules

HERE = SPECPATH
ROOT = HERE + "/.."
import glob
datas = [(ROOT + "/filmlook/static", "filmlook/static")] + \
    [(f, "looks") for f in glob.glob(ROOT + "/looks/*.json")]      # built-in looks only, not looks/user (yours)
binaries, hidden = [], collect_submodules("filmlook") + collect_submodules("uvicorn")
for pkg in ("certifi", "open_clip", "timm", "torchvision", "rawpy", "tokenizers", "sentencepiece", "safetensors", "huggingface_hub"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h
hidden += collect_submodules("transformers.models.gemma") + collect_submodules("transformers.models.siglip") + \
    collect_submodules("transformers.models.auto") + ["transformers.tokenization_utils_tokenizers"]

a = Analysis([HERE + "/pyrolab_server.py"], pathex=[ROOT], binaries=binaries, datas=datas, hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "IPython", "jupyter", "pytest", "playwright", "notebook",
                       "tensorboard"],
             noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="pyrolab-server", console=True,
          target_arch="arm64", codesign_identity=None)
coll = COLLECT(exe, a.binaries, a.datas, name="server")
