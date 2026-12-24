"""配置与路径。

全部设置保存在 %APPDATA%/VideoSubtitleTranslatorWin/config.json,
对应 Android 版里的 SharedPreferences。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict

APP_NAME = "VideoSubtitleTranslatorWin"

# 默认接口预设(与 Android 版保持一致)
PRESETS = [
    ("Groq · whisper-large-v3", "https://api.groq.com/openai/v1", "whisper-large-v3"),
    ("OpenAI · whisper-1", "https://api.openai.com/v1", "whisper-1"),
    ("硅基流动 · SenseVoiceSmall", "https://api.siliconflow.cn/v1", "FunAudioLLM/SenseVoiceSmall"),
]

DEFAULT_BASE_URL = PRESETS[0][1]
DEFAULT_MODEL = PRESETS[0][2]
GOOGLE_TRANSLATE_ENDPOINT = "https://translate.googleapis.com/translate_a/single"

DEFAULTS: Dict[str, Any] = {
    # ---- 识别 ----
    "language": "en",                       # en / ja / cn
    "mode": "offline",                      # offline / online
    "api_key": "",
    "base_url": DEFAULT_BASE_URL,
    "model": DEFAULT_MODEL,
    # ---- 翻译 ----
    "translate_engine": "auto",             # auto / google / openai / offline / none
    "translate_endpoint": GOOGLE_TRANSLATE_ENDPOINT,
    "translate_base_url": "",
    "translate_api_key": "",
    "translate_model": "gpt-4o-mini",
    "online_fallback": True,                # 离线翻译不可用时允许在线兜底
    "original_only": False,                 # 仅识别原文,不翻译
    "partial_translate": True,              # 翻译半句预览
    # ---- 音频 ----
    "audio_device": None,                   # 回环设备索引,None = 跟随系统默认输出
    "sensitivity": 100,                     # 声音门限 30–500
    "segment_seconds": 8,                   # 在线识别最长音频段 3–20 秒
    # ---- 悬浮字幕 ----
    "overlay_enabled": True,
    "overlay_click_through": False,
    "display_mode": 0,                      # 0 双语 / 1 仅译文 / 2 仅原文
    "overlay_opacity": 85,                  # 20–100
    "overlay_font_size": 20,                # 14–32
    "cinema_font_size": 34,                 # 20–64
    "font_family": "Microsoft YaHei UI",
    "overlay_x": None,
    "overlay_y": None,
    "cinema_y": None,
    # ---- 其它 ----
    "stop_minutes": 0,                      # 0 = 不限时
    "keep_awake": False,                    # 运行时不进入睡眠
    "export_offset_ms": 0,
    "window_geometry": "",
}


def app_dir() -> Path:
    """应用数据目录(%APPDATA%/VideoSubtitleTranslatorWin)。"""
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def models_dir() -> Path:
    path = app_dir() / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return app_dir() / "config.json"


def history_path() -> Path:
    return app_dir() / "subtitles.db"


def bundled_models_dir() -> Path:
    """项目自带的 models/ 目录(内含可直接导入的 Vosk ZIP)。"""
    return Path(__file__).resolve().parent.parent.parent / "models"


class Config:
    """线程安全的键值设置,写盘防抖。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path else config_path()
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = dict(DEFAULTS)
        self._dirty = False
        self.load()

    # ---------- 读写 ----------

    def load(self) -> None:
        with self._lock:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key, value in raw.items():
                        if key in DEFAULTS:
                            self._data[key] = value
            except FileNotFoundError:
                pass
            except Exception:
                # 配置损坏时不阻塞启动,沿用默认值
                pass
            self._dirty = False

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            payload = json.dumps(self._data, ensure_ascii=False, indent=2, sort_keys=True)
            self._dirty = False
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            pass

    # ---------- 取值 ----------

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key, default))

    def get_int(self, key: str, low: int, high: int) -> int:
        try:
            value = int(self.get(key, DEFAULTS.get(key, low)))
        except (TypeError, ValueError):
            value = int(DEFAULTS.get(key, low))
        return max(low, min(high, value))

    def get_bool(self, key: str) -> bool:
        return bool(self.get(key, DEFAULTS.get(key, False)))

    def get_str(self, key: str) -> str:
        value = self.get(key, DEFAULTS.get(key, ""))
        return "" if value is None else str(value)

    # ---------- 赋值 ----------

    def set(self, key: str, value: Any, *, save: bool = True) -> None:
        with self._lock:
            if self._data.get(key) == value:
                return
            self._data[key] = value
            self._dirty = True
        if save:
            self.save()

    def update(self, values: Dict[str, Any], *, save: bool = True) -> None:
        with self._lock:
            changed = False
            for key, value in values.items():
                if key in DEFAULTS and self._data.get(key) != value:
                    self._data[key] = value
                    changed = True
            if changed:
                self._dirty = True
        if save and changed:
            self.save()

    def as_dict(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._data)

    # ---------- 便捷属性 ----------

    @property
    def language(self) -> str:
        value = self.get_str("language")
        return value if value in ("en", "ja", "cn") else "en"

    @property
    def online_asr(self) -> bool:
        return self.get_str("mode") == "online"

    def language_label(self, lang: str | None = None) -> str:
        return {"en": "英语", "ja": "日语", "cn": "中文"}.get(lang or self.language, "英语")

    def display_mode(self) -> int:
        return self.get_int("display_mode", 0, 2)
