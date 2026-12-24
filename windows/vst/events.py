"""后台流水线 → 界面的线程安全事件总线。

对应 Android 版的 SubtitleBus。Tk 不是线程安全的,
所以后台线程只负责往队列里塞事件,界面线程定时取走。
"""

from __future__ import annotations

import queue
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class Partial:
    """半句识别结果(实时预览)。"""

    raw: str
    translated: str = ""


@dataclass
class Final:
    """一句识别完成的结果(已写入字幕库)。"""

    raw: str
    translated: str = ""


@dataclass
class Status:
    """流水线状态变化。"""

    message: str
    running: bool = True


@dataclass
class Diag:
    """每秒一次的运行诊断。"""

    level: int = 0
    finals: int = 0
    captured_sec: int = 0
    translate_fails: int = 0


@dataclass
class Hint:
    """悬浮字幕上的提示文案,None 表示清除。"""

    message: Optional[str] = None


@dataclass
class Error:
    message: str


class EventBus:
    """满队列时丢弃最旧事件,保证界面永远跟得上当前播放。"""

    def __init__(self, maxsize: int = 1024) -> None:
        self._queue: "queue.Queue" = queue.Queue(maxsize=maxsize)

    def post(self, event) -> None:
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                pass

    def drain(self) -> List[object]:
        items: List[object] = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items
