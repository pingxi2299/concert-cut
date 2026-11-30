"""把歌詞翻成台灣繁體中文。

後端：
- claude：呼叫已登入的 Claude Code（`claude -p`），用你的 Claude 訂閱方案額度
  （官方支援的 headless 用法；訂閱方案從 Agent SDK 每月額度扣，不影響平常對話的用量）
- deepl：DeepL API，需要設定環境變數 DEEPL_API_KEY（免費方案每月 50 萬字）
- none：不翻譯
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from typing import Protocol

LANG_NAME = {"ko": "韓文", "ja": "日文", "en": "英文", "zh": "中文"}


class TranslateError(RuntimeError):
    pass


class Translator(Protocol):
    name: str

    def translate(self, lines: list[str], language: str | None) -> list[str]: ...


def _unique(lines: list[str]) -> list[str]:
    return list(dict.fromkeys(l.strip() for l in lines if l.strip()))


class ClaudeCodeTranslator:
    name = "claude"

    def __init__(self, timeout: float = 300.0) -> None:
        self.exe = shutil.which("claude")
        if not self.exe:
            raise TranslateError("找不到 Claude Code（claude 指令）。請先安裝並登入，或改用 DeepL")
        self.timeout = timeout

    def translate(self, lines: list[str], language: str | None) -> list[str]:
        unique = _unique(lines)
        if not unique:
            return ["" for _ in lines]
        lang = LANG_NAME.get(language or "", "外語")
        prompt = (
            f"以下是一首{lang}歌曲的歌詞，每個元素是一句。請逐句翻成自然、好懂的台灣繁體中文，"
            "當作演唱會影片的字幕。保持順序和句數完全相同、一句對一句，不要合併或拆開，"
            "英文或已經是中文的句子也要翻成中文。只輸出 JSON 字串陣列，不要任何其他文字。\n\n"
            + json.dumps(unique, ensure_ascii=False)
        )
        for _attempt in range(2):
            with tempfile.TemporaryDirectory() as tmp:  # 在空資料夾執行，不讀到任何專案設定
                try:
                    out = subprocess.run(
                        [self.exe, "-p", prompt, "--output-format", "json"],
                        capture_output=True, text=True, timeout=self.timeout, cwd=tmp,
                        stdin=subprocess.DEVNULL,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise TranslateError("Claude Code 翻譯逾時") from exc
            if out.returncode != 0:
                raise TranslateError(f"Claude Code 執行失敗：{(out.stderr or out.stdout).strip()[:300]}")
            try:
                result = json.loads(out.stdout).get("result", "")
                start, end = result.index("["), result.rindex("]") + 1
                translated = json.loads(result[start:end])
            except (ValueError, json.JSONDecodeError):
                continue
            if isinstance(translated, list) and len(translated) == len(unique):
                table = dict(zip(unique, (str(t).strip() for t in translated)))
                return [table.get(l.strip(), "") for l in lines]
        raise TranslateError("Claude Code 回傳的翻譯格式不對（句數對不上）")


class DeepLTranslator:
    name = "deepl"

    def __init__(self, key: str | None = None) -> None:
        self.key = key or os.environ.get("DEEPL_API_KEY", "")
        if not self.key:
            raise TranslateError("沒有設定 DEEPL_API_KEY")
        host = "api-free.deepl.com" if self.key.endswith(":fx") else "api.deepl.com"
        self.url = f"https://{host}/v2/translate"

    def translate(self, lines: list[str], language: str | None) -> list[str]:
        unique = _unique(lines)
        if not unique:
            return ["" for _ in lines]
        data = [("target_lang", "ZH-HANT")] + [("text", l) for l in unique]
        if language in ("ko", "ja", "en"):
            data.append(("source_lang", language.upper()))
        req = urllib.request.Request(
            self.url,
            data=urllib.parse.urlencode(data).encode(),
            headers={"Authorization": f"DeepL-Auth-Key {self.key}", "User-Agent": "concert-cut"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode())
        except Exception as exc:
            raise TranslateError(f"DeepL 翻譯失敗：{exc}") from exc
        table = dict(zip(unique, (t["text"] for t in result["translations"])))
        return [table.get(l.strip(), "") for l in lines]


def get_translator(name: str = "auto") -> Translator | None:
    """auto：有 Claude Code 就用，沒有再看 DeepL，都沒有就不翻譯（回傳 None）。"""
    if name == "none":
        return None
    if name == "claude":
        return ClaudeCodeTranslator()
    if name == "deepl":
        return DeepLTranslator()
    for cls in (ClaudeCodeTranslator, DeepLTranslator):
        try:
            return cls()
        except TranslateError:
            continue
    return None
