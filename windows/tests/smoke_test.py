"""冒烟测试:不依赖真实音频设备,验证配置 / 字幕库 / 导出 / 模型安装 / 界面构建。

用法:
    python tests/smoke_test.py           # 基础检查
    python tests/smoke_test.py --full    # 额外把项目自带模型真正导入一次
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="vst-smoke-"))
os.environ["APPDATA"] = str(TMP)  # 让配置/模型/数据库都落在临时目录

PASSED = []
FAILED = []


def check(name: str, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        FAILED.append((name, f"{type(exc).__name__}: {exc}"))
        print(f"[FAIL] {name} -> {type(exc).__name__}: {exc}")
    else:
        PASSED.append(name)
        print(f"[ ok ] {name}")


# ------------------------------------------------------------------ 配置


def test_config() -> None:
    from vst.config import Config, app_dir

    cfg = Config()
    assert cfg.get_str("mode") == "offline"
    assert cfg.language == "en"
    cfg.set("language", "ja")
    cfg.set("overlay_font_size", 26)
    assert Config().get_int("overlay_font_size", 12, 48) == 26
    assert Config().language == "ja"
    assert app_dir().is_dir()


# ------------------------------------------------------------------ 字幕库


def test_history() -> None:
    from vst.history import History, HistoryFilter, SubtitleEntry

    history = History(TMP / "test.db")
    now = int(time.time() * 1000)
    for index in range(5):
        history.add(
            SubtitleEntry(
                session="会话A" if index < 3 else "会话B",
                at=now + index,
                elapsed_ms=index * 1000,
                raw=f"hello {index}",
                translated=f"你好 {index}",
                language="en",
            )
        )
    assert history.count() == 5
    assert history.count(HistoryFilter(query="hello 2")) == 1
    assert history.count(HistoryFilter(session="会话A")) == 3
    rows = history.query(limit=10, ascending=True)
    assert [row.raw for row in rows] == [f"hello {i}" for i in range(5)]
    assert sorted(history.sessions()) == ["会话A", "会话B"]

    first = rows[0]
    first.translated = "改过的译文"
    first.favorite = True
    history.update(first)
    assert history.count(HistoryFilter(favorites=True)) == 1
    assert history.query(HistoryFilter(query="改过的"))[0].translated == "改过的译文"

    history.delete(first.id)
    assert history.count() == 4
    assert history.clear(HistoryFilter(session="会话B")) == 2
    assert history.count() == 2
    history.close()


# ------------------------------------------------------------------ 导出


def test_exporter() -> None:
    from vst.exporter import export, text, time_str
    from vst.history import SubtitleEntry

    entries = [
        SubtitleEntry(session="S", at=0, elapsed_ms=1200, raw="hello", translated="你好", language="en"),
        SubtitleEntry(
            session="S", at=0, elapsed_ms=4200, raw="world", translated="世界", language="en", favorite=True
        ),
    ]
    assert time_str(3_661_500) == "01:01:01,500"
    assert time_str(3_661_500, vtt=True) == "01:01:01.500"
    assert text(entries[0], 0) == "hello\n你好"
    assert text(entries[0], 1) == "你好"
    assert text(entries[0], 2) == "hello"

    srt = export(entries, "SRT", 0, 0)
    assert "00:00:01,200 --> 00:00:04,200" in srt
    assert "hello\n你好" in srt
    vtt = export(entries, "VTT", 1, 500)
    assert vtt.startswith("WEBVTT")
    assert "00:00:01.700 --> " in vtt
    payload = export(entries, "JSON")
    assert '"translated": "世界"' in payload
    txt = export(entries, "TXT", 2)
    assert txt == "hello\n\nworld"

    try:
        export(entries + [SubtitleEntry("T", 0, 0, "a", "b", "en")], "SRT")
    except ValueError:
        pass
    else:
        raise AssertionError("多会话导出 SRT 应当报错")


# ------------------------------------------------------------------ 音频/识别工具


def test_audio_helpers() -> None:
    from vst.audio import LinearResampler, list_loopback_devices
    import numpy as np

    resampler = LinearResampler(48000, 16000)
    source = np.sin(np.arange(48000, dtype=np.float32) / 50.0)
    out = resampler.process(source)
    assert abs(len(out) - 16000) < 64, f"重采样长度异常:{len(out)}"

    passthrough = LinearResampler(16000, 16000)
    assert len(passthrough.process(source)) == 48000

    devices = list_loopback_devices()
    print(f"      回环设备 {len(devices)} 个:" + ", ".join(d.name for d in devices[:3]))


def test_asr_tools() -> None:
    from vst.asr import to_wav
    from vst.pipeline import compute_rms

    pcm = b"\x00\x00" * 1000
    wav = to_wav(pcm)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert len(wav) == 44 + len(pcm)
    assert compute_rms(pcm) == 0.0
    loud = (b"\x00\x10") * 100  # 4096
    assert abs(compute_rms(loud) - 4096) < 1


# ------------------------------------------------------------------ 翻译调度


def test_translation_wiring() -> None:
    from vst.translate import ArgosTranslator, TranslationService

    service = TranslationService(engine="none", source_lang="en", online_fallback=False)
    assert service.translate("hello") is None
    service.close()

    chinese = TranslationService(engine="auto", source_lang="cn", online_fallback=False)
    assert chinese.translate("你好世界") == "你好世界"
    chinese.close()

    print(f"      离线翻译(Argos)可用:{ArgosTranslator.available()}")


# ------------------------------------------------------------------ 模型


def test_models() -> None:
    from vst import modelman

    assert modelman.info("en").dir_name == "vosk-model-en"
    assert not modelman.is_ready("en")
    zips = modelman.bundled_zips()
    print(f"      项目自带模型 ZIP:{[p.name for p in zips]}")
    for path in zips:
        assert modelman.guess_lang_from_zip(path) in ("en", "ja", "cn"), path.name
    assert modelman.guess_lang_from_zip("vosk-model-small-ja-0.22.zip") == "ja"


def test_model_import() -> None:
    from vst import modelman

    zips = [p for p in modelman.bundled_zips() if modelman.guess_lang_from_zip(p) == "en"]
    if not zips:
        print("      (跳过:项目 models/ 下没有英语 ZIP)")
        return
    modelman.import_zip("en", zips[0], on_progress=lambda _p: None)
    assert modelman.is_ready("en"), "导入后模型应当就绪"
    assert modelman.status_text("en").endswith("已就绪 ✓")
    assert modelman.model_dir("en").is_dir()


# ------------------------------------------------------------------ 界面


def test_gui() -> None:
    import tkinter as tk

    from vst.overlay import SubtitleOverlay
    from vst.ui import MainWindow

    root = tk.Tk()
    root.withdraw()
    window = MainWindow(root)
    overlay = SubtitleOverlay(root, window.config, window)
    root.update_idletasks()
    overlay.show()
    overlay.update_text("hello world", "你好,世界")
    overlay.set_hint("测试提示")
    overlay.set_paused(True)
    root.update_idletasks()
    root.update()
    assert overlay.visible
    overlay.show_cinema()
    root.update()
    assert overlay.cinema_visible()
    overlay.hide_cinema()
    overlay.minimize_to_bubble()
    root.update()
    overlay.refresh()
    root.update()
    overlay.hide()
    window.history.close()
    root.destroy()


TESTS = [
    ("配置读写", test_config),
    ("字幕库 CRUD", test_history),
    ("导出 TXT/SRT/VTT/JSON", test_exporter),
    ("音频重采样与设备枚举", test_audio_helpers),
    ("WAV 打包与电平计算", test_asr_tools),
    ("翻译调度", test_translation_wiring),
    ("模型路径与 ZIP 识别", test_models),
    ("界面与悬浮字幕构建", test_gui),
]


def main() -> int:
    full = "--full" in sys.argv
    if full:
        TESTS.append(("模型 ZIP 实际导入", test_model_import))
    print(f"临时数据目录:{TMP}\n")
    for name, fn in TESTS:
        check(name, fn)
    print(f"\n通过 {len(PASSED)} / {len(TESTS)}")
    if FAILED:
        print("失败项:")
        for name, reason in FAILED:
            print(f"  - {name}: {reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
