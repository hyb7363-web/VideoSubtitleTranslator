"""字幕导出:TXT / SRT / VTT / JSON。

对应 Android 版的 SubtitleExporter.kt。
时间轴取自识别时刻,独立于网络翻译延迟,并非播放器的精确时间轴;
有固定偏差时可在「设置」里填毫秒偏移校准。
"""

from __future__ import annotations

import json
from typing import Iterable, List, Sequence

from .history import SubtitleEntry

FORMATS = ("TXT", "SRT", "VTT", "JSON")

EXTENSIONS = {"TXT": "txt", "SRT": "srt", "VTT": "vtt", "JSON": "json"}

DISPLAY_MODES = ("双语", "仅译文", "仅原文")


def display_mode_label(mode: int) -> str:
    return DISPLAY_MODES[mode] if 0 <= mode < len(DISPLAY_MODES) else DISPLAY_MODES[0]


def text(entry: SubtitleEntry, mode: int = 0) -> str:
    """按显示模式取一条字幕的展示文本。"""
    if mode == 1:
        return entry.translated or entry.raw
    if mode == 2:
        return entry.raw
    parts = [part for part in (entry.raw, entry.translated) if part]
    seen: List[str] = []
    for part in parts:
        if part not in seen:
            seen.append(part)
    return "\n".join(seen)


def time_str(ms: int, vtt: bool = False) -> str:
    total = max(0, int(ms))
    return "%02d:%02d:%02d%s%03d" % (
        total // 3_600_000,
        total // 60_000 % 60,
        total // 1000 % 60,
        "." if vtt else ",",
        total % 1000,
    )


def export(
    entries: Sequence[SubtitleEntry],
    fmt: str,
    mode: int = 0,
    offset_ms: int = 0,
) -> str:
    fmt = (fmt or "TXT").upper()
    if fmt == "JSON":
        return _export_json(entries)
    if fmt == "TXT":
        return "\n\n".join(text(entry, mode) for entry in entries)

    if len({entry.session for entry in entries}) > 1:
        raise ValueError("时间轴导出请先选择单个会话")

    vtt = fmt == "VTT"
    ordered = sorted(entries, key=lambda item: item.elapsed_ms)
    lines: List[str] = ["WEBVTT", ""] if vtt else []
    previous_end = 0
    for index, entry in enumerate(ordered):
        start = max(previous_end, max(0, entry.elapsed_ms + offset_ms))
        next_start = (
            ordered[index + 1].elapsed_ms + offset_ms if index + 1 < len(ordered) else None
        )
        end = min(start + 4000, next_start if next_start is not None else start + 3000)
        end = max(end, start + 1)
        previous_end = end
        lines.append(str(index + 1))
        lines.append(f"{time_str(start, vtt)} --> {time_str(end, vtt)}")
        lines.append(text(entry, mode).replace("\r", "").replace("\n\n", "\n"))
        lines.append("")
    return "\n".join(lines)


def _export_json(entries: Iterable[SubtitleEntry]) -> str:
    payload = [
        {
            "id": entry.id,
            "session": entry.session,
            "at": entry.at,
            "elapsedMs": entry.elapsed_ms,
            "language": entry.language,
            "raw": entry.raw,
            "translated": entry.translated,
            "favorite": entry.favorite,
        }
        for entry in entries
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def suggest_filename(fmt: str, stamp: str) -> str:
    ext = EXTENSIONS.get((fmt or "TXT").upper(), "txt")
    return f"字幕_{stamp}.{ext}"
