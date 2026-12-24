"""语音识别:离线 Vosk + 在线 OpenAI 兼容转写接口。

对应 Android 版的 AsrEngine.kt 与 OnlineTranscriber.kt。
"""

from __future__ import annotations

import gc
import json
import struct
from typing import Callable, Optional

import requests

SAMPLE_RATE = 16000

LANGUAGE_TO_ISO = {"en": "en", "ja": "ja", "cn": "zh"}


class AsrError(RuntimeError):
    pass


# ---------------------------------------------------------------- 离线:Vosk


class VoskEngine:
    """Vosk 离线流式识别封装。

    feed / poll_partial 必须在同一个线程(音频捕获线程)上调用。
    """

    def __init__(
        self,
        model_dir: str,
        sample_rate: int = SAMPLE_RATE,
        on_partial: Optional[Callable[[str], None]] = None,
        on_final: Optional[Callable[[str], None]] = None,
    ) -> None:
        try:
            import vosk  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise AsrError("缺少语音识别库 vosk,请先执行:pip install -r requirements.txt") from exc

        self._vosk = vosk
        self._on_partial = on_partial
        self._on_final = on_final
        try:
            vosk.SetLogLevel(-1)
        except Exception:
            pass
        try:
            self._model = vosk.Model(model_dir)
        except Exception as exc:
            raise AsrError(f"加载离线识别模型失败:{exc}") from exc
        self._recognizer = vosk.KaldiRecognizer(self._model, float(sample_rate))

    def feed(self, data: bytes) -> None:
        """喂入 PCM;返回 True 时说明一句话完整落下。"""
        if not data:
            return
        if self._recognizer.AcceptWaveform(data):
            text = self._text_of(self._recognizer.Result(), "text")
            if text and self._on_final:
                self._on_final(text)

    def poll_partial(self) -> None:
        text = self._text_of(self._recognizer.PartialResult(), "partial")
        if text and self._on_partial:
            self._on_partial(text)

    def reset(self) -> None:
        """丢弃当前上下文(静音很久后重新开始)。"""
        try:
            self._recognizer.Reset()
        except Exception:
            pass

    def close(self) -> None:
        # vosk 的 Model / KaldiRecognizer 没有显式 close,
        # 这里主动断开引用并触发一次回收,释放底层 native 内存。
        self._recognizer = None
        self._model = None
        gc.collect()

    @staticmethod
    def _text_of(payload: str, key: str) -> str:
        try:
            return str(json.loads(payload).get(key, "")).strip()
        except Exception:
            return ""


# ------------------------------------------------------------ 在线:转写接口


class OnlineTranscriber:
    """调用 OpenAI 兼容的 /audio/transcriptions 接口。

    默认适配 Groq(whisper-large-v3,有免费额度),也可填 OpenAI 官方、
    硅基流动等任何兼容该协议的服务。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        language: str,
        connect_timeout: float = 10.0,
        read_timeout: float = 60.0,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = api_key or ""
        self.model = model or "whisper-1"
        self.language = LANGUAGE_TO_ISO.get(language, "en")
        self.timeout = (connect_timeout, read_timeout)

    def transcribe(self, wav: bytes) -> str:
        if not self.base_url:
            raise AsrError("在线识别需要填写接口地址")
        url = f"{self.base_url}/audio/transcriptions"
        files = {"file": ("audio.wav", wav, "audio/wav")}
        data = {
            "model": self.model,
            "language": self.language,
            "response_format": "json",
        }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            resp = requests.post(url, headers=headers, data=data, files=files, timeout=self.timeout)
        except requests.RequestException as exc:
            raise AsrError(f"转写请求失败:{exc}") from exc
        if not 200 <= resp.status_code < 300:
            detail = (resp.text or "").strip()[:300]
            raise AsrError(f"转写接口返回 HTTP {resp.status_code} {detail}")
        try:
            return str(resp.json().get("text", "")).strip()
        except Exception:
            return resp.text.strip()


def to_wav(
    pcm: bytes,
    sample_rate: int = SAMPLE_RATE,
    channels: int = 1,
    bits_per_sample: int = 16,
) -> bytes:
    """把 16kHz/16bit/单声道的裸 PCM 包装成 WAV 文件字节。"""
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        len(pcm),
    )
    return header + pcm
