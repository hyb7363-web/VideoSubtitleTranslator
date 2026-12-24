"""Windows 版实时视频字幕翻译 —— 图形界面入口。

双击 run.bat 启动(会自动准备虚拟环境和依赖)。
想在控制台看日志,直接执行:python main.pyw
"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _report(exc: BaseException) -> None:
    from vst.config import app_dir

    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        log = app_dir() / "crash.log"
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"\n===== {stamp} =====\n{detail}")
    except Exception:
        log = None
    try:
        import tkinter.messagebox as messagebox

        messagebox.showerror(
            "启动失败",
            f"{exc}\n\n详细信息已写入:\n{log}" if log else str(exc),
        )
    except Exception:
        print(detail, file=sys.stderr)


def main() -> int:
    try:
        from vst.ui import run

        run()
        return 0
    except BaseException as exc:  # noqa: BLE001 - 顶层兜底,避免闪退看不到原因
        _report(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
