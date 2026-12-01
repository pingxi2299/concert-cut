"""分析與輸出的共用流程：命令列與網頁介面都呼叫這裡。"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from . import media
from .segment import SegmentParams, segment
from .timeline import Timeline

Log = Callable[[str], None]
Progress = Callable[[int, int, str], None]


def _noop_log(_: str) -> None:
    pass


def _noop_progress(_d: int, _t: int, _l: str = "") -> None:
    pass


def project_dir(video: Path, output_root: Path) -> Path:
    return output_root / video.stem


def _cache_key(video: Path) -> dict:
    st = video.stat()
    return {"source": str(video), "size": st.st_size, "mtime": st.st_mtime}


def analyze(
    video: Path,
    output_root: Path,
    params: SegmentParams | None = None,
    reclassify: bool = False,
    log: Log = _noop_log,
    progress: Progress = _noop_progress,
    setlist_text: str | None = None,
    online: bool = True,
    artist: str | None = None,
    setlist_ordered: bool | None = None,
) -> Path:
    """分析影片並寫出 timeline.json，接著辨識歌名，回傳 timeline.json 的路徑。"""
    video = video.expanduser().resolve()
    if not video.exists():
        raise media.MediaError(f"找不到影片：{video}")
    out_dir = project_dir(video, output_root.expanduser().resolve())
    out_dir.mkdir(parents=True, exist_ok=True)
    info = media.probe(video)

    from .classify import FrameScores, classify  # 延後載入：torch 很大

    frames_path = out_dir / "frames.npz"
    meta_path = out_dir / "frames_meta.json"
    key = _cache_key(video)
    cached = (
        not reclassify
        and frames_path.exists()
        and meta_path.exists()
        and json.loads(meta_path.read_text()) == key
    )
    if cached:
        log("使用已存的音訊分析結果")
        scores = FrameScores.load(frames_path)
    else:
        t0 = time.time()
        log("抽取音訊……")
        audio = media.load_audio(video)
        log("分析音訊（第一次執行會先下載模型，約 350MB）……")
        scores = classify(audio, progress=lambda d, t: progress(d, t, "秒"))
        scores.save(frames_path)
        meta_path.write_text(json.dumps(key))
        log(f"音訊分析花了 {time.time() - t0:.0f} 秒")

    tl = Timeline(source=str(video), duration=info.duration, segments=segment(scores, info.duration, params))
    tl.assign_labels()

    tl_path = out_dir / "timeline.json"
    if tl_path.exists():
        shutil.copy(tl_path, tl_path.with_suffix(".json.bak"))
        log("舊的 timeline.json 已備份成 timeline.json.bak")
    tl.save(tl_path)
    identify(
        tl_path, setlist_text=setlist_text, online=online, artist=artist,
        setlist_ordered=setlist_ordered, log=log, progress=progress,
    )
    return tl_path


def load_meta(project: Path) -> dict:
    """專案的其他資訊（目前只有歌手），存在 project.json。"""
    path = project / "project.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_meta(project: Path, **values) -> None:
    meta = load_meta(project)
    meta.update(values)
    (project / "project.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def identify(
    timeline_path: Path,
    setlist_text: str | None = None,
    online: bool = True,
    overwrite: bool = False,
    log: Log = _noop_log,
    progress: Progress = _noop_progress,
    artist: str | None = None,
    setlist_ordered: bool | None = None,
) -> dict:
    """辨識歌名並存回 timeline.json。

    歌單會存成專案資料夾裡的 setlist.txt、歌手存在 project.json；沒給時沿用上次存的。
    """
    from .songid import ShazamRecognizer, identify as run_identify, parse_setlist

    setlist_path = timeline_path.parent / "setlist.txt"
    if setlist_text is not None:
        setlist_path.write_text(setlist_text.strip() + "\n" if setlist_text.strip() else "", encoding="utf-8")
    elif setlist_path.exists():
        setlist_text = setlist_path.read_text(encoding="utf-8")
    setlist = parse_setlist(setlist_text) if setlist_text else []
    if artist is not None:
        save_meta(timeline_path.parent, artist=artist.strip())
    artist = (artist if artist is not None else load_meta(timeline_path.parent).get("artist", "")).strip()
    if setlist_ordered is not None:
        save_meta(timeline_path.parent, setlist_ordered=setlist_ordered)
    else:
        setlist_ordered = load_meta(timeline_path.parent).get("setlist_ordered", True)

    tl = Timeline.load(timeline_path)
    if not tl.songs():
        return {"total": 0, "missing": []}
    if not online and not setlist:
        log("沒有連網也沒有歌單：跳過歌名辨識")
        return {"total": len(tl.songs()), "missing": [s.label for s in tl.songs() if not s.title], "skipped": True}

    recognizer = ShazamRecognizer() if online else None
    lyrics = None
    if online and (artist or setlist):
        from .lyricsid import LyricsRecognizer

        try:
            lyrics = LyricsRecognizer(artist or None, setlist or None, log=log, progress=progress)
        except Exception as exc:  # 抓不到歌詞：跳過這一步，不影響其他方法
            log(f"⚠️ 抓不到歌詞（{exc}），跳過歌詞比對")
    try:
        report = run_identify(
            tl, setlist or None, recognizer, overwrite=overwrite, lyrics_recognizer=lyrics,
            setlist_ordered=setlist_ordered, log=log, progress=progress,
        )
    except BaseException:
        tl.save(timeline_path)  # 被取消或出錯：已經認出的歌名先存起來
        raise
    finally:
        if recognizer is not None:
            recognizer.close()
    tl.save(timeline_path)
    if report.missing and not setlist:
        tip = "提供歌單（每行一首）就能自動填上歌名"
        if not artist:
            tip += "；或告訴我歌手是誰，可以用歌詞比對"
        log(f"💡 有 {len(report.missing)} 首認不出來。{tip}。")
    return report.to_dict()


def render(
    timeline_path: Path,
    indices: list[int] | None = None,
    pad: float = 2.0,
    copy: bool = False,
    progress: Progress = _noop_progress,
    burn: bool = False,
    export_dir: Path | None = None,
) -> list[Path]:
    """輸出指定段落（timeline.segments 的索引）；indices=None 時輸出全部歌曲。

    export_dir：影片要放哪裡，預設是專案資料夾。
    """
    from .render import render_segments

    tl = Timeline.load(timeline_path)
    if indices is None:
        indices = [i for i, s in enumerate(tl.segments) if s.kind == "song"]
    return render_segments(
        tl, timeline_path.parent, indices, pad=pad, copy=copy, progress=progress, burn=burn, export_dir=export_dir
    )


def make_subtitles(
    timeline_path: Path,
    labels: list[str] | None = None,
    translator: str = "auto",
    whisper_fallback: bool = False,
    redo: bool = False,
    log: Log = _noop_log,
    progress: Progress = _noop_progress,
) -> dict:
    """幫歌曲產生歌詞字幕：抓有時間的歌詞 → 對齊到現場版 → 翻譯，存進 subtitles.json。

    歌詞來源順序：專案 lyrics/ 資料夾裡你放的檔案 → LRCLIB →（whisper_fallback 時）直接用聽寫內容。
    """
    from .lyricsid import WHISPER_MODEL, cached_aliases, clip_audio
    from .subtitles import (
        SongSubtitles, SubLine, SubtitleStore, align, detect_language, fetch_synced_lyrics,
        find_user_lyrics, parse_lyrics, transcribe_words,
    )
    from .translate import TranslateError, get_translator

    project = timeline_path.parent
    tl = Timeline.load(timeline_path)
    src = Path(tl.source)
    artist = load_meta(project).get("artist", "")
    aliases = cached_aliases(artist) if artist else []
    songs = [s for s in tl.songs() if not labels or s.label in labels]
    store = SubtitleStore(project)
    report: dict = {"done": [], "missing": [], "skipped": [], "translator": None, "warnings": []}

    tr = None
    try:
        tr = get_translator(translator)
    except TranslateError as exc:
        log(f"⚠️ {exc}；這次只有原文字幕")
    if tr is None and translator != "none":
        log("沒有可用的翻譯（Claude Code 或 DeepL），只產生原文字幕")
    report["translator"] = tr.name if tr else None

    def translate(song: SongSubtitles) -> None:
        if not tr or song.language == "zh" or not song.lines:
            return
        try:
            texts = tr.translate([l.text for l in song.lines], song.language)
        except TranslateError as exc:
            log(f"  ⚠️ {song.label} 翻譯失敗：{exc}")
            report["warnings"].append(f"{song.label} 翻譯失敗")
            return
        for line, t in zip(song.lines, texts):
            line.translation = t or None
        song.translator = tr.name

    for n, seg in enumerate(songs):
        progress(n, len(songs), seg.label)
        name = f"{seg.label}" + (f"「{seg.title}」" if seg.title else "")
        existing = store.find(seg.start, seg.end)
        if existing and not redo:
            if tr and existing.language != "zh" and any(l.translation is None for l in existing.lines):
                translate(existing)
                store.save()
                log(f"  {name}：補上翻譯")
            else:
                log(f"  {name}：已經有字幕，略過（要重做請勾選「重新產生」）")
            report["skipped"].append(seg.label)
            continue

        text, source = None, None
        user = find_user_lyrics(project, seg.label, seg.title)
        if user:
            text, source = user, "file"
        elif seg.title:
            found = fetch_synced_lyrics(seg.title, aliases or ([artist] if artist else []), seg.cover_of)
            if found:
                text, source = found[0], "lrclib"
        lines = parse_lyrics(text) if text else []
        if not lines and not whisper_fallback:
            why = "沒有歌名" if not seg.title else "找不到歌詞"
            log(f"  {name}：{why}，跳過。可以把歌詞放到 lyrics/{seg.label}.lrc（或 .txt）")
            report["missing"].append(seg.label)
            continue

        language = detect_language(lines) if lines else None
        log(f"  {name}：聽寫中……")
        words, tsegs = transcribe_words(clip_audio(src, seg.start, seg.duration), language, WHISPER_MODEL)
        progress(n, len(songs), seg.label)  # 取消的檢查點
        sub_lines, ratio = align(lines, words, seg.start, seg.end) if lines else ([], 0.0)
        if not sub_lines:
            if not whisper_fallback:
                log(f"  ⚠️ {name}：歌詞和現場對不起來，跳過")
                report["missing"].append(seg.label)
                continue
            source, ratio = "whisper", 1.0
            sub_lines = [SubLine(seg.start + t["start"], seg.start + t["end"], t["text"], anchored=True) for t in tsegs if t["text"]]
            language = language or detect_language([type("L", (), {"text": t["text"]})() for t in tsegs])
        if source != "whisper" and ratio < 0.15:
            log(f"  ⚠️ {name}：只有 {ratio:.0%} 的句子直接對上，時間可能不太準")
            report["warnings"].append(f"{seg.label} 對齊可能不準")
        song = SongSubtitles(
            label=seg.label, title=seg.title, source=source, language=language,
            start=seg.start, end=seg.end, lines=sub_lines, anchored_ratio=round(ratio, 3),
        )
        translate(song)
        store.put(song)
        store.save()  # 每首做完就存，取消時已完成的會保留
        src_name = {"file": "你的歌詞檔", "lrclib": "LRCLIB", "whisper": "Whisper 聽寫"}[source]
        log(f"  {name}：{len(sub_lines)} 句（{src_name}，直接對上 {ratio:.0%}）" + ("，已翻譯" if song.translator else ""))
        report["done"].append(seg.label)
    progress(len(songs), len(songs), "完成")
    return report
