"""实时视频字幕翻译(英/日 → 中) —— Windows 版。

仿 Android 版 VideoSubtitleTranslator 实现:
用 WASAPI 回环捕获系统里任意播放器正在发出的声音,
经语音识别 + 翻译后以悬浮字幕实时显示中文。
"""

__version__ = "2.0"
__all__ = ["__version__"]
