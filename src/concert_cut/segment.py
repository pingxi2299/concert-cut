"""把逐秒分數變成「歌曲 / MC / 其他」段落。純函式，不碰模型，方便測試與調參。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .classify import FrameScores
from .timeline import Segment

MUSIC, SPEECH, OTHER = 0, 1, 2
_KIND = {MUSIC: "song", SPEECH: "mc", OTHER: "other"}


@dataclass
class SegmentParams:
    music_threshold: float = 0.4  # 音樂分數高於此值才算音樂
    speech_threshold: float = 0.35  # 講話分數高於此值、且高於音樂分數，才算講話
    smooth_window: int = 5  # 多數決平滑的視窗（格數，必須是奇數）
    min_run: float = 3.0  # 短於此秒數的片段併入相鄰片段
    min_song: float = 60.0  # 短於此秒數的音樂段落不算歌曲（歸為其他）
    max_song: float = 360.0  # 超過此秒數的歌曲，試著在音樂最弱處切成兩首（0 = 不切）
    max_mc_gap: float = 30.0  # 夾在兩段 MC 中間、不超過此秒數的「其他」併成 MC（歡呼、笑聲、停頓）
    intro_threshold: float = 0.2  # 歌曲前後音樂分數仍高於此值的部分（小聲的前奏／尾奏）併進歌曲
    max_extend: float = 20.0  # 前奏／尾奏最多往外補幾秒（0 = 不補）
    min_dip: float = 0.1  # 切點的音樂分數至少要比整段中位數低這麼多，才算「明顯的停頓」


def frame_labels(scores: FrameScores, p: SegmentParams) -> np.ndarray:
    labels = np.full(len(scores.times), OTHER, dtype=np.int8)
    labels[scores.music >= p.music_threshold] = MUSIC
    is_speech = (scores.speech >= p.speech_threshold) & (scores.speech > scores.music)
    labels[is_speech] = SPEECH
    return labels


def majority_smooth(labels: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return labels.copy()
    if window % 2 == 0:
        raise ValueError("smooth_window 必須是奇數")
    half = window // 2
    padded = np.pad(labels, half, mode="edge")
    out = np.empty_like(labels)
    for i in range(len(labels)):
        counts = np.bincount(padded[i : i + window], minlength=3)
        # 平手時保留原本的標籤
        best = counts.max()
        out[i] = labels[i] if counts[labels[i]] == best else counts.argmax()
    return out


def _runs(labels: np.ndarray) -> list[list[int]]:
    """[[label, start_idx, end_idx(不含)], ...]"""
    runs: list[list[int]] = []
    for i, lab in enumerate(labels):
        if runs and runs[-1][0] == lab:
            runs[-1][2] = i + 1
        else:
            runs.append([int(lab), i, i + 1])
    return runs


def _merge_same(runs: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for r in runs:
        if out and out[-1][0] == r[0]:
            out[-1][2] = r[2]
        else:
            out.append(list(r))
    return out


def _absorb_short(runs: list[list[int]], min_frames: int) -> list[list[int]]:
    """反覆把最短的過短片段併入較長的鄰居，直到沒有過短片段。"""
    runs = _merge_same(runs)
    while len(runs) > 1:
        lengths = [r[2] - r[1] for r in runs]
        i = int(np.argmin(lengths))
        if lengths[i] >= min_frames:
            break
        if i == 0:
            target = 1
        elif i == len(runs) - 1:
            target = i - 1
        else:
            target = i - 1 if lengths[i - 1] >= lengths[i + 1] else i + 1
        runs[target][1] = min(runs[target][1], runs[i][1])
        runs[target][2] = max(runs[target][2], runs[i][2])
        del runs[i]
        runs = _merge_same(runs)
    return runs


def segment(scores: FrameScores, duration: float, p: SegmentParams | None = None) -> list[Segment]:
    p = p or SegmentParams()
    if len(scores.times) == 0:
        return []
    hop = scores.hop
    labels = majority_smooth(frame_labels(scores, p), p.smooth_window)
    runs = _absorb_short(_runs(labels), max(1, round(p.min_run / hop)))

    # 太短的音樂段落不算歌曲
    min_song_frames = round(p.min_song / hop)
    for r in runs:
        if r[0] == MUSIC and r[2] - r[1] < min_song_frames:
            r[0] = OTHER
    runs = _merge_same(runs)

    # MC 中間的短暫「其他」（觀眾歡呼、大笑、停頓）算進 MC
    max_gap_frames = round(p.max_mc_gap / hop)
    for i in range(1, len(runs) - 1):
        if (
            runs[i][0] == OTHER
            and runs[i - 1][0] == SPEECH
            and runs[i + 1][0] == SPEECH
            and runs[i][2] - runs[i][1] <= max_gap_frames
        ):
            runs[i][0] = SPEECH
    runs = _merge_same(runs)
    runs = extend_songs(runs, scores, p)

    segments: list[Segment] = []
    for lab, s, e in runs:
        if lab == MUSIC and p.max_song > 0:
            pieces = split_long_song(scores, s, e, p)
        else:
            pieces = [(s, e)]
        segments += [Segment(kind=_KIND[lab], start=a * hop, end=min(b * hop, duration)) for a, b in pieces]
    return segments


def extend_songs(runs: list[list[int]], scores: FrameScores, p: SegmentParams) -> list[list[int]]:
    """把歌曲前後「音樂已經開始、但還很小聲」的部分補回歌曲。

    前奏剛下時觀眾尖叫，模型常把尖叫當成講話，導致前奏被判成 MC。
    只要那幾秒的音樂分數仍 ≥ intro_threshold，就從相鄰的非歌曲段落借過來。
    """
    max_frames = round(p.max_extend / scores.hop)
    if max_frames <= 0:
        return runs
    music = scores.music
    for i, r in enumerate(runs):
        if r[0] != MUSIC:
            continue
        if i > 0 and runs[i - 1][0] != MUSIC:  # 往前補前奏
            prev = runs[i - 1]
            j, limit = r[1], max(prev[1], r[1] - max_frames)
            while j - 1 >= limit and music[j - 1] >= p.intro_threshold:
                j -= 1
            prev[2] = r[1] = j
        if i < len(runs) - 1 and runs[i + 1][0] != MUSIC:  # 往後補尾奏
            nxt = runs[i + 1]
            j, limit = r[2], min(nxt[2], r[2] + max_frames)
            while j < limit and music[j] >= p.intro_threshold:
                j += 1
            nxt[1] = r[2] = j
    return [r for r in runs if r[2] > r[1]]


def _moving_average(x: np.ndarray, window: int) -> np.ndarray:
    if window <= 1 or len(x) < window:
        return x.astype(float)
    return np.convolve(np.pad(x, window // 2, mode="edge"), np.ones(window) / window, mode="valid")


def split_long_song(scores: FrameScores, s: int, e: int, p: SegmentParams) -> list[tuple[int, int]]:
    """歌曲太長時，多半是兩首歌中間停頓太短被合在一起了。

    在音樂分數（扣掉觀眾聲）最低的地方切開，兩邊都至少要 min_song 秒；
    找不到明顯的低點就不切，避免把真的很長的歌切錯。會遞迴處理切開後仍太長的部分。
    """
    hop = scores.hop
    max_frames = round(p.max_song / hop)
    min_frames = round(p.min_song / hop)
    if e - s <= max_frames or e - s < 2 * min_frames:
        return [(s, e)]
    strength = _moving_average(scores.music[s:e] - 0.5 * scores.crowd[s:e], 5)
    lo, hi = min_frames, (e - s) - min_frames
    k = lo + int(np.argmin(strength[lo:hi]))
    if np.median(strength) - strength[k] < p.min_dip:
        return [(s, e)]
    cut = s + k
    return split_long_song(scores, s, cut, p) + split_long_song(scores, cut, e, p)
