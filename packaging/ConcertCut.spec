# PyInstaller 打包設定：uv run pyinstaller packaging/ConcertCut.spec --noconfirm
# 先執行 packaging/bundle_ffmpeg.sh build/ffmpeg 準備好 ffmpeg（packaging/build_app.sh 會一起做）
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).parent
import re

VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "src/concert_cut/__init__.py").read_text()).group(1)

datas = [
    (str(ROOT / "src/concert_cut/web/static"), "concert_cut/web/static"),
    (str(ROOT / "build/ffmpeg"), "ffmpeg"),
]
binaries = []
hiddenimports = [
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on",
    "concert_cut.cli", "concert_cut.songid", "concert_cut.lyricsid", "concert_cut.subtitles",
    "concert_cut.translate", "concert_cut.burn", "concert_cut.classify", "concert_cut.evaluate",
]
for pkg in ("mlx", "mlx_whisper", "shazamio", "shazamio_core", "ytmusicapi", "webview", "tiktoken", "tiktoken_ext"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [str(ROOT / "packaging/launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "jupyter", "notebook", "sphinx"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Concert Cut",
    console=False,
    target_arch="arm64",
    codesign_identity=None,  # 沒有 Apple 開發者帳號：ad-hoc 簽章
)
coll = COLLECT(exe, a.binaries, a.datas, name="Concert Cut")
app = BUNDLE(
    coll,
    name="Concert Cut.app",
    icon=str(ROOT / "packaging/ConcertCut.icns"),
    bundle_identifier="io.github.pingxi2299.concertcut",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "Concert Cut",
        "CFBundleShortVersionString": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "13.0",
        "LSApplicationCategoryType": "public.app-category.video",
        "NSHumanReadableCopyright": "AGPL-3.0",
    },
)
