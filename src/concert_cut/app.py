"""Concert Cut 桌面 App：原生視窗裡跑本機網頁介面。

和 `concert-cut ui` 一樣的介面，差別是：
- 用 macOS 原生視窗（WKWebView），不用開瀏覽器
- 選影片、選資料夾用原生的 Finder 視窗
- 分析結果、時間軸、字幕由 App 自己存在 ~/Library/Application Support/Concert Cut/projects/，
  使用者不用管；每場演唱會第一次輸出時才選影片要放哪裡，之後記住
- 打包成 .app 時會一起帶 ffmpeg，使用者不用安裝 Homebrew
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path

APP_NAME = "Concert Cut"
SUPPORT_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
PROJECTS_DIR = SUPPORT_DIR / "projects"
LOG_FILE = Path.home() / "Library" / "Logs" / APP_NAME / "concert-cut.log"
VIDEO_TYPES = ("影片 (*.mov;*.mp4;*.m4v;*.mkv;*.avi;*.webm;*.MOV;*.MP4)",)


def _bundle_dir() -> Path | None:
    """打包後的 App 內部資源資料夾（PyInstaller 會設定 sys._MEIPASS）。"""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else None


def _setup_environment() -> None:
    """從 Finder 打開的 App 沒有終端機的 PATH：補上內建 ffmpeg、Claude Code、Homebrew 的位置。"""
    extra = []
    bundle = _bundle_dir()
    if bundle and (bundle / "ffmpeg" / "bin").is_dir():
        extra.append(str(bundle / "ffmpeg" / "bin"))  # 內建的 ffmpeg 優先
    home = Path.home()
    extra += [str(home / ".local" / "bin"), str(home / ".claude" / "local"), "/opt/homebrew/bin", "/usr/local/bin"]
    current = os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    os.environ["PATH"] = os.pathsep.join([*extra, current])
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def _redirect_logs() -> None:
    """打包後沒有終端機：把輸出寫到 ~/Library/Logs/Concert Cut/，出問題時可以看。"""
    if not getattr(sys, "frozen", False):
        return
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    stream = open(LOG_FILE, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    sys.stdout = sys.stderr = stream
    print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 啟動 =====")


OUTPUT_FOLDERS = {"songs", "mc", "other"}  # 輸出的影片，搬專案時不複製


def migrate_old_workspace(support_dir: Path = SUPPORT_DIR, projects_dir: Path = PROJECTS_DIR) -> list[str]:
    """舊版（0.3.0 第一版 App）讓使用者先選一個存放資料夾。新版改成 App 自己保管專案資料：

    把舊資料夾裡的專案資料（時間軸、分析結果、字幕，不含輸出的影片）複製進來，
    已經輸出過的場次，輸出資料夾設成原本的位置，影片照樣認得；還沒輸出過的，第一次輸出時再選。
    硬碟沒接上時下次再試。
    """
    import json
    import shutil

    settings = support_dir / "settings.json"
    if not settings.exists():
        return []
    try:
        old_root = Path(json.loads(settings.read_text(encoding="utf-8")).get("output_dir") or "")
    except (ValueError, OSError):
        return []
    if not str(old_root) or not old_root.is_dir():
        return []  # 外接硬碟沒接上：先不動，下次打開再搬
    moved = []
    for tl in sorted(old_root.glob("*/timeline.json")):
        src = tl.parent
        dst = projects_dir / src.name
        if dst.exists():
            continue
        shutil.copytree(src, dst, ignore=lambda d, names: [n for n in names if Path(d) == src and n in OUTPUT_FOLDERS])
        meta_path = dst / "project.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        if any((src / f).is_dir() for f in OUTPUT_FOLDERS):  # 已經輸出過：之後繼續輸出到原處
            meta.setdefault("export_dir", str(src))
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        moved.append(src.name)
    settings.rename(support_dir / "settings.migrated.json")
    if moved:
        print(f"已從 {old_root} 搬入專案：{', '.join(moved)}")
    return moved


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NativeApi:
    """網頁裡用 window.pywebview.api.xxx() 呼叫的原生功能。"""

    def _window(self):
        import webview

        return webview.windows[0]

    def pick_video(self) -> str | None:
        import webview

        result = self._window().create_file_dialog(webview.FileDialog.OPEN, file_types=VIDEO_TYPES)
        return result[0] if result else None

    def pick_folder(self) -> str | None:
        import webview

        start = Path.home() / "Movies"
        result = self._window().create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(start if start.is_dir() else Path.home())
        )
        if isinstance(result, (list, tuple)):
            return result[0] if result else None
        return result or None


def main() -> None:
    _redirect_logs()
    _setup_environment()

    import uvicorn
    import webview

    from .web.server import create_app

    def migrate():
        try:
            migrate_old_workspace()
        except Exception as exc:  # 搬不過去也不要讓 App 打不開
            print(f"搬移舊專案失敗：{exc}")

    # 在背景搬：舊資料夾在外接硬碟時 macOS 會先問權限，不能卡住視窗
    threading.Thread(target=migrate, daemon=True).start()

    port = _free_port()
    app = create_app(PROJECTS_DIR, ask_export_dir=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):  # 等伺服器準備好（最多 10 秒）
        if server.started:
            break
        time.sleep(0.05)

    window = webview.create_window(
        APP_NAME,
        f"http://127.0.0.1:{port}/",
        js_api=NativeApi(),
        width=1440,
        height=900,
        min_size=(1000, 680),
        background_color="#0e0f12",
        text_select=True,
    )

    def on_closing():
        """有工作在跑（分析、辨識、字幕、輸出）時，關視窗前先確認，避免輸出到一半被中斷。"""
        job = app.state.jobs.running
        if job is None or job.status != "running":
            return True
        names = {"analyze": "分析", "identify": "辨識歌名", "subtitles": "產生字幕", "render": "輸出影片"}
        return window.create_confirmation_dialog(
            "還有工作在進行",
            f"「{names.get(job.kind, job.kind)}」還沒完成，現在關閉會中斷，輸出到一半的檔案會不完整。確定要關閉嗎？",
        )

    window.events.closing += on_closing
    webview.start()
    server.should_exit = True  # 視窗關掉就結束


if __name__ == "__main__":
    main()
