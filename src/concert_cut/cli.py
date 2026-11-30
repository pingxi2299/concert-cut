"""命令列入口：concert-cut analyze / render / eval / ui。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import media, pipeline
from .segment import SegmentParams
from .timeline import Timeline, format_time

KIND_ZH = {"song": "歌曲", "mc": "MC", "other": "其他"}


def _bar(done: int, total: int, label: str = "") -> None:
    width = 30
    filled = int(width * done / max(total, 1))
    sys.stderr.write(f"\r  [{'█' * filled}{' ' * (width - filled)}] {done}/{total} {label}")
    if done >= total:
        sys.stderr.write("\n")
    sys.stderr.flush()


def _resolve_timeline(path: Path) -> Path:
    return path / "timeline.json" if path.is_dir() else path


ARTIST_REQUIRED = "請用 --artist 指定歌手／團體（用來比對歌詞、辨識歌名）；不連網時可以加 --no-online 略過"


def cmd_analyze(args: argparse.Namespace) -> int:
    if not args.no_online and not (args.artist or "").strip():
        print(f"❌ {ARTIST_REQUIRED}", file=sys.stderr)
        return 2
    video = Path(args.video).expanduser().resolve()
    info = media.probe(video)
    print(f"🎬 {video.name}  {format_time(info.duration)}  {info.width}x{info.height} {info.codec}")
    params = SegmentParams(
        music_threshold=args.music_threshold,
        speech_threshold=args.speech_threshold,
        min_song=args.min_song,
        max_song=args.max_song,
        max_mc_gap=args.max_mc_gap,
        intro_threshold=args.intro_threshold,
        max_extend=args.max_extend,
        min_run=args.min_run,
    )
    tl_path = pipeline.analyze(
        video,
        Path(args.output),
        params,
        reclassify=args.reclassify,
        log=lambda m: print(f"   {m}"),
        progress=_bar,
        setlist_text=_read_setlist(args.setlist),
        online=not args.no_online,
        artist=args.artist,
        setlist_ordered=False if args.setlist_unordered else None,
    )
    tl = Timeline.load(tl_path)
    print()
    for seg in tl.segments:
        mark = "🎵" if seg.kind == "song" else "🎤" if seg.kind == "mc" else "  "
        name = f"  {seg.title}" + (f" — {seg.artist}" if seg.artist else "") if seg.title else ""
        print(
            f"{mark} {seg.label:<10} {format_time(seg.start):>9} – {format_time(seg.end):<9}"
            f" ({seg.duration / 60:4.1f} 分) {KIND_ZH[seg.kind]}{name}"
        )
    print(f"\n✅ 偵測到 {len(tl.songs())} 首歌，時間軸存在：{tl_path}")
    print("   可以直接修改 timeline.json，或執行 concert-cut ui 用網頁修改。")
    return 0


def _read_setlist(path: str | None) -> str | None:
    if not path:
        return None
    p = Path(path).expanduser()
    if not p.is_file():
        raise media.MediaError(f"找不到歌單檔：{p}")
    return p.read_text(encoding="utf-8")


def cmd_identify(args: argparse.Namespace) -> int:
    tl_path = _resolve_timeline(Path(args.timeline).expanduser())
    saved = pipeline.load_meta(tl_path.parent).get("artist", "")
    if not args.no_online and not ((args.artist or "").strip() or saved):
        print(f"❌ {ARTIST_REQUIRED}", file=sys.stderr)
        return 2
    report = pipeline.identify(
        tl_path,
        setlist_text=_read_setlist(args.setlist),
        online=not args.no_online,
        overwrite=args.overwrite,
        log=lambda m: print(f"   {m}"),
        progress=_bar,
        artist=args.artist,
        setlist_ordered=False if args.setlist_unordered else (True if args.setlist_ordered else None),
    )
    tl = Timeline.load(tl_path)
    print()
    for seg in tl.songs():
        src = {"shazam": "Shazam", "lyrics": "歌詞", "setlist": "歌單", "manual": "手動"}.get(seg.title_source or "", "")
        name = (seg.title or "（沒有歌名）") + (f" — {seg.artist}" if seg.artist else "")
        if seg.cover_of:
            name += f"（原唱 {seg.cover_of}）"
        print(f"🎵 {seg.label:<10} {format_time(seg.start):>9}  {name}  {f'[{src}]' if src else ''}")
    if report.get("missing"):
        print(f"\n💡 還有 {len(report['missing'])} 首沒有歌名：可以用 --setlist 提供歌單，或在 concert-cut ui 裡直接輸入。")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    tl_path = _resolve_timeline(Path(args.timeline).expanduser())
    tl = Timeline.load(tl_path)
    if not tl.songs():
        print("時間軸裡沒有歌曲，沒有東西可以輸出。", file=sys.stderr)
        return 1
    print(f"🎞️  輸出 {len(tl.songs())} 首歌{'（快速模式：起點對齊關鍵影格）' if args.copy else ''}……")
    if args.burn and args.copy:
        print("❌ 燒字幕需要重新編碼，不能和 --copy 一起用", file=sys.stderr)
        return 2
    outputs = pipeline.render(tl_path, pad=args.pad, copy=args.copy, progress=_bar, burn=args.burn)
    print(f"✅ 完成，輸出在：{outputs[0].parent}")
    return 0


def cmd_subtitles(args: argparse.Namespace) -> int:
    tl_path = _resolve_timeline(Path(args.timeline).expanduser())
    print("📝 產生歌詞字幕（每首歌要用 Whisper 聽寫，約 30 秒～1 分鐘）……")
    report = pipeline.make_subtitles(
        tl_path,
        labels=args.songs or None,
        translator=args.translator,
        whisper_fallback=args.whisper_fallback,
        redo=args.redo,
        log=lambda m: print(f"   {m}"),
        progress=_bar,
    )
    print(f"\n✅ 完成 {len(report['done'])} 首" + (f"，缺歌詞 {len(report['missing'])} 首" if report["missing"] else ""))
    print("   執行 concert-cut render 時會一起輸出 .srt；加 --burn 會把字幕燒進影片。")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .evaluate import evaluate_files

    report = evaluate_files(_resolve_timeline(Path(args.timeline).expanduser()), Path(args.truth).expanduser())
    print(report.to_text())
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    from .web.server import serve

    serve(Path(args.output), port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="concert-cut", description="自動剪輯演唱會影片")
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("analyze", help="分析影片，產生 timeline.json")
    a.add_argument("video", help="影片檔")
    a.add_argument("-o", "--output", default="output", help="輸出資料夾（預設 output/）")
    a.add_argument("--reclassify", action="store_true", help="忽略快取，重跑音訊模型")
    a.add_argument("--setlist", help="歌單檔（每行一首），用來填入 Shazam 認不出來的歌名")
    a.add_argument("--no-online", action="store_true", help="不連網（不使用 Shazam 和歌詞比對）")
    a.add_argument("--artist", help="歌手／團體名稱（必填，除非 --no-online）：用歌詞比對辨識歌名")
    a.add_argument("--setlist-unordered", action="store_true", help="歌單不照順序（只當候選，可以多放可能會唱的歌）")
    d = SegmentParams()
    a.add_argument("--music-threshold", type=float, default=d.music_threshold, help="音樂分數門檻")
    a.add_argument("--speech-threshold", type=float, default=d.speech_threshold, help="講話分數門檻")
    a.add_argument("--min-song", type=float, default=d.min_song, help="最短歌曲秒數")
    a.add_argument("--max-song", type=float, default=d.max_song, help="超過此秒數的歌曲試著切成兩首（0 = 不切）")
    a.add_argument("--max-mc-gap", type=float, default=d.max_mc_gap, help="MC 中間不超過此秒數的「其他」併成 MC")
    a.add_argument("--intro-threshold", type=float, default=d.intro_threshold, help="音樂分數高於此值的前奏／尾奏併進歌曲")
    a.add_argument("--max-extend", type=float, default=d.max_extend, help="前奏／尾奏最多往外補幾秒（0 = 不補）")
    a.add_argument("--min-run", type=float, default=d.min_run, help="短於此秒數的片段併入鄰居")
    a.set_defaults(func=cmd_analyze)

    i = sub.add_parser("identify", help="辨識歌名（Shazam → 歌單）")
    i.add_argument("timeline", help="timeline.json 或它所在的資料夾")
    i.add_argument("--setlist", help="歌單檔（每行一首）；沒給時沿用專案裡上次存的 setlist.txt")
    i.add_argument("--no-online", action="store_true", help="不連網，只用歌單")
    i.add_argument("--artist", help="歌手／團體名稱：用歌詞比對辨識；沒給時沿用專案上次存的")
    order = i.add_mutually_exclusive_group()
    order.add_argument("--setlist-unordered", action="store_true", help="歌單不照順序（只當候選，可以多放可能會唱的歌）")
    order.add_argument("--setlist-ordered", action="store_true", help="歌單照演出順序（預設；認不出來的依序填入）")
    i.add_argument("--overwrite", action="store_true", help="重新辨識之前自動填入的歌名（手動輸入的永遠保留）")
    i.set_defaults(func=cmd_identify)

    r = sub.add_parser("render", help="依 timeline.json 輸出整首歌")
    r.add_argument("timeline", help="timeline.json 或它所在的資料夾")
    r.add_argument("--pad", type=float, default=2.0, help="每首歌前後多留幾秒（預設 2）")
    r.add_argument("--copy", action="store_true", help="不重新編碼（很快，但起點可能差幾秒）")
    r.add_argument("--burn", action="store_true", help="把歌詞字幕燒進影片（需先執行 subtitles）")
    r.set_defaults(func=cmd_render)

    s = sub.add_parser("subtitles", help="產生歌詞字幕（對齊現場版、翻譯成中文）")
    s.add_argument("timeline", help="timeline.json 或它所在的資料夾")
    s.add_argument("--songs", nargs="*", help="只做這幾首（例如 song_01 song_03）；不給就全部")
    s.add_argument("--translator", choices=["auto", "claude", "deepl", "none"], default="auto",
                   help="翻譯：auto（預設，有 Claude Code 就用，其次 DeepL）、claude、deepl、none")
    s.add_argument("--whisper-fallback", action="store_true", help="找不到歌詞時，直接用 Whisper 聽寫內容當字幕（準確度差）")
    s.add_argument("--redo", action="store_true", help="已經有字幕的歌也重新產生")
    s.set_defaults(func=cmd_subtitles)

    e = sub.add_parser("eval", help="跟標準答案比對")
    e.add_argument("timeline", help="timeline.json 或它所在的資料夾")
    e.add_argument("truth", help="標準答案 JSON")
    e.set_defaults(func=cmd_eval)

    u = sub.add_parser("ui", help="開啟網頁介面")
    u.add_argument("-o", "--output", default="output", help="輸出資料夾（預設 output/）")
    u.add_argument("--port", type=int, default=8765, help="連接埠（預設 8765）")
    u.add_argument("--no-browser", action="store_true", help="不要自動打開瀏覽器")
    u.set_defaults(func=cmd_ui)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except media.MediaError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
