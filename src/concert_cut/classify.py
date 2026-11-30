"""逐秒判斷音訊是「音樂」、「講話」還是「觀眾聲」。

用的是 Audio Spectrogram Transformer（AST，AudioSet 527 類），全部在本機跑。
輸出每一秒的三種分數，存成快取，調整分段規則時不用重跑模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

MODEL_ID = "MIT/ast-finetuned-audioset-10-10-0.4593"
SAMPLE_RATE = 16000

# AudioSet 標籤 → 我們關心的三種分數（取群組內最大值）
MUSIC_LABELS = ["Music", "Singing"]
SPEECH_LABELS = [
    "Speech",
    "Male speech, man speaking",
    "Female speech, woman speaking",
    "Conversation",
    "Narration, monologue",
]
CROWD_LABELS = ["Cheering", "Applause", "Crowd", "Screaming", "Chant", "Whoop", "Yell"]


@dataclass
class FrameScores:
    """每一格（預設 1 秒）的分數。times 是每格的中心時間。"""

    times: np.ndarray
    music: np.ndarray
    speech: np.ndarray
    crowd: np.ndarray
    hop: float

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            path, times=self.times, music=self.music, speech=self.speech, crowd=self.crowd, hop=self.hop
        )

    @classmethod
    def load(cls, path: Path) -> FrameScores:
        d = np.load(path)
        return cls(d["times"], d["music"], d["speech"], d["crowd"], float(d["hop"]))


def classify(
    audio: np.ndarray,
    hop: float = 1.0,
    window: float = 4.0,
    batch_size: int = 16,
    progress=None,
) -> FrameScores:
    """以 window 秒的視窗、每 hop 秒滑動一次，算出每格的分數。"""
    import torch
    from transformers import ASTFeatureExtractor, ASTForAudioClassification

    device = "mps" if torch.backends.mps.is_available() else "cpu"
    extractor = ASTFeatureExtractor.from_pretrained(MODEL_ID)
    model = ASTForAudioClassification.from_pretrained(MODEL_ID).to(device).eval()

    label2id = model.config.label2id
    groups = {
        name: [label2id[l] for l in labels]
        for name, labels in (("music", MUSIC_LABELS), ("speech", SPEECH_LABELS), ("crowd", CROWD_LABELS))
    }

    total = len(audio) / SAMPLE_RATE
    n_frames = max(1, int(np.ceil(total / hop)))
    times = (np.arange(n_frames) + 0.5) * hop
    half = int(window * SAMPLE_RATE / 2)
    scores = {name: np.zeros(n_frames, dtype=np.float32) for name in groups}

    for b in range(0, n_frames, batch_size):
        idx = range(b, min(b + batch_size, n_frames))
        clips = []
        for i in idx:
            c = int(times[i] * SAMPLE_RATE)
            clip = audio[max(0, c - half) : c + half]
            if len(clip) < SAMPLE_RATE // 4:  # 太短的尾巴補零，避免特徵抽取出錯
                clip = np.pad(clip, (0, SAMPLE_RATE // 4 - len(clip)))
            clips.append(clip)
        feats = extractor(clips, sampling_rate=SAMPLE_RATE, return_tensors="pt")
        with torch.no_grad():
            probs = torch.sigmoid(model(**{k: v.to(device) for k, v in feats.items()}).logits).cpu().numpy()
        for name, ids in groups.items():
            scores[name][b : b + len(idx)] = probs[:, ids].max(axis=1)
        if progress:
            progress(min(b + batch_size, n_frames), n_frames)

    return FrameScores(times, scores["music"], scores["speech"], scores["crowd"], hop)
