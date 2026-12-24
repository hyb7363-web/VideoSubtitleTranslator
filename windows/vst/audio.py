"""WASAPI 回环音频捕获。

对应 Android 版的 MediaProjection + AudioPlaybackCapture:
抓取系统正在播放的声音(视频/音乐/浏览器里的一切),
统一重采样为 16kHz / 16bit / 单声道 PCM。

Android 上受制于对方应用是否允许被内录;
Windows 上 WASAPI 回环是系统级能力,绝大多数播放器都能抓到。
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Callable, List, Optional

import numpy as np

TARGET_RATE = 16000
# 流水线里统一用这个采样率(Vosk 小模型与在线转写都以 16kHz 为佳)
SAMPLE_RATE = TARGET_RATE


class AudioError(RuntimeError):
    """音频设备不可用或不支持回环捕获。"""


@dataclass
class LoopbackDevice:
    index: int
    name: str
    samplerate: int
    channels: int

    @property
    def label(self) -> str:
        return f"{self.name} · {self.samplerate}Hz {self.channels}ch"


def _import_pyaudio():
    try:
        import pyaudiowpatch as pyaudio  # type: ignore
    except Exception as exc:  # pragma: no cover - 依赖缺失
        raise AudioError(
            "缺少音频库 PyAudioWPatch,请先执行:pip install -r requirements.txt"
        ) from exc
    return pyaudio


def list_loopback_devices() -> List[LoopbackDevice]:
    """列出所有可用的回环设备(即每个输出设备的镜像输入端)。"""
    pyaudio = _import_pyaudio()
    audio = pyaudio.PyAudio()
    devices: List[LoopbackDevice] = []
    try:
        for info in audio.get_loopback_device_info_generator():
            devices.append(
                LoopbackDevice(
                    index=int(info["index"]),
                    name=str(info["name"]),
                    samplerate=int(info["defaultSampleRate"]),
                    channels=max(1, int(info["maxInputChannels"])),
                )
            )
    finally:
        audio.terminate()
    return devices


def default_loopback_device() -> LoopbackDevice:
    """当前系统默认播放设备对应的回环端点。"""
    pyaudio = _import_pyaudio()
    audio = pyaudio.PyAudio()
    try:
        info = audio.get_default_wasapi_loopback()
        return LoopbackDevice(
            index=int(info["index"]),
            name=str(info["name"]),
            samplerate=int(info["defaultSampleRate"]),
            channels=max(1, int(info["maxInputChannels"])),
        )
    except Exception as exc:
        raise AudioError(f"找不到系统默认输出设备的回环端点:{exc}") from exc
    finally:
        audio.terminate()


def resolve_device(index: Optional[int]) -> LoopbackDevice:
    """按配置里的设备索引取设备;无效或未设置时回落到系统默认输出。"""
    if index is not None:
        try:
            pyaudio = _import_pyaudio()
            audio = pyaudio.PyAudio()
            try:
                info = audio.get_device_info_by_index(int(index))
                if info.get("isLoopbackDevice"):
                    return LoopbackDevice(
                        index=int(info["index"]),
                        name=str(info["name"]),
                        samplerate=int(info["defaultSampleRate"]),
                        channels=max(1, int(info["maxInputChannels"])),
                    )
            finally:
                audio.terminate()
        except Exception:
            pass
    return default_loopback_device()


class LinearResampler:
    """轻量线性插值重采样,带跨块状态,避免块边界出现咔哒声。"""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.step = float(src_rate) / float(dst_rate)
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0.0
        self._passthrough = abs(self.step - 1.0) < 1e-9

    def process(self, samples: np.ndarray) -> np.ndarray:
        if self._passthrough:
            return samples
        if samples.size:
            self._buf = np.concatenate((self._buf, samples.astype(np.float32)))
        if self._buf.size < 2:
            return np.zeros(0, dtype=np.float32)

        count = int((self._buf.size - 1 - self._pos) / self.step) + 1
        if count <= 0:
            return np.zeros(0, dtype=np.float32)

        index = self._pos + np.arange(count, dtype=np.float64) * self.step
        out = np.interp(index, np.arange(self._buf.size, dtype=np.float64), self._buf)
        consumed = int(np.floor(index[-1]))
        self._pos = float(index[-1] - consumed)
        self._buf = self._buf[consumed:]
        # 极端情况下防止缓冲无限增长
        if self._buf.size > 1 << 20:
            self._buf = self._buf[-4096:]
            self._pos = 0.0
        return out.astype(np.float32)

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0.0


class LoopbackCapture:
    """持续把系统声音转成 16kHz/16bit/单声道 PCM 块,放进队列供流水线消费。"""

    def __init__(
        self,
        device_index: Optional[int] = None,
        target_rate: int = TARGET_RATE,
        frames_per_buffer: int = 1024,
        queue_size: int = 400,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.device_index = device_index
        self.target_rate = target_rate
        self.frames_per_buffer = frames_per_buffer
        self.on_error = on_error

        self.device: Optional[LoopbackDevice] = None
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=queue_size)
        self._audio = None
        self._stream = None
        self._resampler: Optional[LinearResampler] = None
        self._lock = threading.Lock()
        self._stopping = threading.Event()

    # ---------- 生命周期 ----------

    def start(self) -> None:
        pyaudio = _import_pyaudio()
        device = resolve_device(self.device_index)
        self.device = device
        self._audio = pyaudio.PyAudio()
        self._resampler = LinearResampler(device.samplerate, self.target_rate)
        self._stopping.clear()

        try:
            self._stream = self._audio.open(
                format=pyaudio.paInt16,
                channels=device.channels,
                rate=device.samplerate,
                input=True,
                input_device_index=device.index,
                frames_per_buffer=self.frames_per_buffer,
                stream_callback=self._callback,
            )
            self._stream.start_stream()
        except Exception as exc:
            self.stop()
            raise AudioError(
                f"无法打开回环设备「{device.name}」:{exc}。"
                "请在「设置」里换一个输出设备,或确认该设备正在使用中。"
            ) from exc

    def stop(self) -> None:
        self._stopping.set()
        stream, audio = self._stream, self._audio
        self._stream = None
        self._audio = None
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if audio is not None:
            try:
                audio.terminate()
            except Exception:
                pass

    # ---------- 数据 ----------

    @property
    def native_rate(self) -> int:
        return self.device.samplerate if self.device else self.target_rate

    def read(self, timeout: float = 0.2) -> Optional[bytes]:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _callback(self, in_data, frame_count, time_info, status_flags):
        pyaudio = _import_pyaudio()
        if self._stopping.is_set():
            return (None, pyaudio.paComplete)
        try:
            self._push(in_data)
        except Exception as exc:  # 回调里绝不能抛异常,否则流会被关掉
            if self.on_error:
                self.on_error(str(exc))
        return (None, pyaudio.paContinue)

    def _push(self, in_data: bytes) -> None:
        device = self.device
        resampler = self._resampler
        if device is None or resampler is None:
            return
        samples = np.frombuffer(in_data, dtype=np.int16)
        if device.channels > 1 and samples.size >= device.channels:
            usable = samples.size - (samples.size % device.channels)
            samples = samples[:usable].reshape(-1, device.channels).mean(axis=1)
        mono = resampler.process(samples.astype(np.float32))
        if mono.size == 0:
            return
        pcm = np.clip(mono, -32768, 32767).astype(np.int16).tobytes()
        self._offer(pcm)

    def _offer(self, pcm: bytes) -> None:
        """队列满时丢掉最旧的一块,保证延迟始终贴近当前播放进度。"""
        with self._lock:
            try:
                self._queue.put_nowait(pcm)
                return
            except queue.Full:
                pass
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(pcm)
            except queue.Full:
                pass

    def flush(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return
