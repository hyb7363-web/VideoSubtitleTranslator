"""识别 + 翻译流水线。

对应 Android 版的 CaptureService.kt:

    系统声音 ── WASAPI 回环 ──► 16kHz PCM
        │
        ├─ 离线模式 ── Vosk 流式识别(半句实时预览 + 整句输出)
        │
        ├─ 在线模式 ── 按说话段切分(能量检测 + 预滚缓冲)
        │              → WAV 上传 /audio/transcriptions → 文本
        ▼
    翻译(在线 / 离线)
        │
        └── 输出 ──┬── Final/Partial 事件 → 悬浮字幕
                   └── 写入 SQLite 字幕库
"""

from __future__ import annotations

import collections
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import numpy as np

from . import modelman
from .asr import AsrError, OnlineTranscriber, VoskEngine, to_wav
from .audio import SAMPLE_RATE, AudioError, LoopbackCapture
from .config import Config
from .events import Diag, EventBus, Final, Hint, Partial, Status
from .history import History, SubtitleEntry
from .translate import TranslationService

# 静音超过该时长则重置识别器上下文,减少对背景音乐的误识别
SILENCE_RESET_MS = 2000
# 电平门限下限:实际门限 = max(该值, 噪声底 × 3),随音量自适应
RMS_MIN_THRESHOLD = 100.0
# 在线模式切段参数(16kHz/16bit/单声道 = 32 字节/毫秒)
BYTES_PER_MS = 32
PRE_ROLL_MS = 240
SEGMENT_SILENCE_MS = 600
MIN_SEGMENT_MS = 400
MAX_SEGMENT_MS = 20000

STATE_IDLE = "idle"
STATE_PREPARING = "preparing"
STATE_RUNNING = "running"
STATE_PAUSED = "paused"


class PipelineError(RuntimeError):
    pass


@dataclass
class _TextRequest:
    raw: str
    epoch: int
    sequence: int
    elapsed_ms: int


@dataclass
class _AudioRequest:
    pcm: bytes
    epoch: int
    elapsed_ms: int


def compute_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    samples = np.frombuffer(pcm, dtype=np.int16)
    if samples.size == 0:
        return 0.0
    values = samples.astype(np.float32)
    return float(np.sqrt(np.mean(values * values)))


class Pipeline:
    """一次「开始实时翻译」对应一个 Pipeline 实例。"""

    def __init__(self, config: Config, bus: EventBus, history: History) -> None:
        self.config = config
        self.bus = bus
        self.history = history

        self._lock = threading.RLock()
        self._state = STATE_IDLE
        self._epoch = 0
        self._stop = threading.Event()
        self._timer: Optional[threading.Timer] = None

        self._capture: Optional[LoopbackCapture] = None
        self._engine: Optional[VoskEngine] = None
        self._transcriber: Optional[OnlineTranscriber] = None
        self._translation: Optional[TranslationService] = None

        self._threads: list[threading.Thread] = []
        self._partial_q: "queue.Queue[_TextRequest]" = queue.Queue(maxsize=1)
        self._final_q: "queue.Queue[_TextRequest]" = queue.Queue(maxsize=8)
        self._segment_q: "queue.Queue[_AudioRequest]" = queue.Queue(maxsize=3)

        self._language = "en"
        self._online_asr = False
        self._original_only = False
        self._partial_translate = True
        self._rms_threshold = RMS_MIN_THRESHOLD
        self._max_segment_ms = MAX_SEGMENT_MS
        self._session = ""
        self._session_start = 0.0

        self._last_partial = ""
        self._sequence = 0
        self._noise_floor = 50.0
        self._last_rms = 0.0
        self._captured_ms = 0
        self._zero_since_ms = 0
        self._last_diag_at = 0.0
        self._last_hint_at = 0.0
        self._finals_count = 0

    # ------------------------------------------------------------ 状态

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_active(self) -> bool:
        return self.state in (STATE_PREPARING, STATE_RUNNING, STATE_PAUSED)

    @property
    def is_running(self) -> bool:
        return self.state in (STATE_RUNNING, STATE_PAUSED)

    @property
    def is_paused(self) -> bool:
        return self.state == STATE_PAUSED

    def stats(self) -> dict:
        translation = self._translation
        return {
            "level": int(self._last_rms),
            "finals": self._finals_count,
            "captured_sec": int(self._captured_ms / 1000),
            "translate_fails": translation.fail_count if translation else 0,
        }

    # ------------------------------------------------------------ 启停

    def start(self) -> None:
        """快速校验配置并启动;重活(加载模型)放到后台线程。"""
        with self._lock:
            if self._state != STATE_IDLE:
                return

            self._language = self.config.language
            self._online_asr = self.config.online_asr
            self._original_only = self.config.get_bool("original_only")
            self._partial_translate = self.config.get_bool("partial_translate")
            self._rms_threshold = float(self.config.get_int("sensitivity", 30, 500))
            self._max_segment_ms = self.config.get_int("segment_seconds", 3, 20) * 1000
            self._noise_floor = 50.0
            self._last_rms = 0.0
            self._captured_ms = 0
            self._zero_since_ms = 0
            self._finals_count = 0
            self._last_partial = ""
            self._sequence = 0
            self._stop.clear()
            self._epoch += 1

            if self._online_asr:
                api_key = self.config.get_str("api_key").strip()
                base_url = self.config.get_str("base_url").strip()
                if not api_key:
                    raise PipelineError("在线识别需要 API Key,请先在上方填写")
                if not base_url.lower().startswith("https://"):
                    raise PipelineError("接口地址需要以 https:// 开头的完整地址,且不带查询参数")
                self._transcriber = OnlineTranscriber(
                    base_url=base_url,
                    api_key=api_key,
                    model=self.config.get_str("model").strip() or "whisper-large-v3",
                    language=self._language,
                )
            else:
                if not modelman.is_ready(self._language):
                    raise PipelineError(
                        f"{modelman.info(self._language).label}识别模型未就绪,"
                        "请先在「识别设置」里下载或导入模型"
                    )

            translation = self._build_translation()
            self._translation = translation
            self._state = STATE_PREPARING

        self._post_status(
            "在线识别模式:正在初始化…" if self._online_asr
            else "正在加载离线语音识别模型(首次约需数秒)…",
            running=True,
        )
        self._start_thread(self._prepare_worker, "vst-prepare")

    def stop(self) -> None:
        with self._lock:
            if self._state == STATE_IDLE:
                return
            self._state = STATE_IDLE
            self._epoch += 1
        self._stop.set()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

        capture, engine = self._capture, self._engine
        if capture is not None:
            capture.stop()
        for thread in list(self._threads):
            if thread.is_alive():
                thread.join(timeout=1.5)
        self._threads.clear()
        if engine is not None:
            engine.close()
        self._capture = None
        self._engine = None
        self._transcriber = None
        if self._translation is not None:
            self._translation.close()
            self._translation = None
        self._drain_all()
        self._post_status("已停止", running=False)

    def toggle_pause(self) -> None:
        with self._lock:
            if self._state == STATE_RUNNING:
                self._state = STATE_PAUSED
                self._epoch += 1
                self._drop_all()
                captured = self._capture
                if captured is not None:
                    captured.flush()
                message = "已暂停字幕,点「继续」恢复"
            elif self._state == STATE_PAUSED:
                self._state = STATE_RUNNING
                self._epoch += 1
                message = "已恢复字幕"
            else:
                return
        self._post_status(message, running=True)

    # ------------------------------------------------------------ 构造

    def _build_translation(self) -> TranslationService:
        engine = self.config.get_str("translate_engine") or "auto"
        fallback = self.config.get_bool("online_fallback")
        base_url = self.config.get_str("translate_base_url").strip() or self.config.get_str("base_url")
        api_key = self.config.get_str("translate_api_key").strip() or self.config.get_str("api_key")
        model = self.config.get_str("translate_model").strip() or "gpt-4o-mini"
        return TranslationService(
            engine=engine,
            source_lang=self._language,
            google_endpoint=self.config.get_str("translate_endpoint"),
            openai_base_url=base_url,
            openai_api_key=api_key,
            openai_model=model,
            online_fallback=fallback,
            original_only=self._original_only,
            notify=lambda message: self._post_status(message, running=True),
        )

    def _start_thread(self, target, name: str) -> threading.Thread:
        thread = threading.Thread(target=target, name=name, daemon=True)
        with self._lock:
            self._threads.append(thread)
        thread.start()
        return thread

    # ------------------------------------------------------------ 准备

    def _prepare_worker(self) -> None:
        try:
            translation = self._translation
            if translation is not None and translation.wants_offline:
                self._start_thread(translation.prepare_offline, "vst-offline-translate")

            if not self._online_asr:
                engine = VoskEngine(
                    model_dir=str(modelman.model_dir(self._language)),
                    sample_rate=SAMPLE_RATE,
                    on_partial=self._on_partial_text,
                    on_final=self._on_final_text,
                )
                if self._stop.is_set():
                    engine.close()
                    return
                self._engine = engine

            # 翻译线程与识别线程
            if self._engine is not None:
                self._start_thread(self._partial_worker, "vst-partial")
                self._start_thread(self._final_worker, "vst-final")
            else:
                self._start_thread(self._segment_worker, "vst-segment")

            capture = LoopbackCapture(
                device_index=self.config.get("audio_device"),
                on_error=lambda msg: self._post_status(f"音频回调异常:{msg}", running=True),
            )
            capture.start()
            self._capture = capture
            self._session_start = time.monotonic()
            self._session = (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                + " · "
                + self.config.language_label(self._language)
            )

            with self._lock:
                if self._state == STATE_PREPARING:
                    self._state = STATE_RUNNING
                    self._epoch += 1

            mode_text = "离线识别" if self._engine is not None else "在线识别"
            target_text = "中文原声字幕" if self._language == "cn" else "中文翻译"
            device = capture.device
            self._post_status(
                f"正在实时字幕({mode_text}):{self.config.language_label(self._language)} → {target_text}。"
                f"正在监听「{device.name if device else '系统默认输出'}」",
                running=True,
            )
            self.bus.post(Hint("等待语音中,去播放视频吧"))

            self._start_thread(self._capture_worker, "vst-capture")
            self._setup_timer()
        except AsrError as exc:
            self._fail(str(exc))
        except AudioError as exc:
            self._fail(str(exc))
        except Exception as exc:  # pragma: no cover - 兜底
            self._fail(f"启动失败:{exc}")

    def _fail(self, message: str) -> None:
        self._post_status(message, running=False)
        self.stop()

    def _setup_timer(self) -> None:
        minutes = self.config.get_int("stop_minutes", 0, 240)
        if minutes <= 0:
            return
        timer = threading.Timer(minutes * 60.0, self._on_timer)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _on_timer(self) -> None:
        minutes = self.config.get_int("stop_minutes", 0, 240)
        self._post_status(f"定时结束:已运行 {minutes} 分钟", running=False)
        self.stop()

    # ------------------------------------------------------------ 捕获循环

    def _capture_worker(self) -> None:
        try:
            if self._engine is not None:
                self._offline_loop()
            else:
                self._segment_capture_loop()
        except Exception as exc:
            if not self._stop.is_set():
                self._post_status(f"音频捕获失败:{exc}", running=False)
                self.stop()

    def _offline_loop(self) -> None:
        engine = self._engine
        capture = self._capture
        if engine is None or capture is None:
            return
        silence_ms = 0
        last_partial_at = 0.0

        while not self._stop.is_set():
            pcm = capture.read(timeout=0.2)
            if pcm is None:
                continue
            if self.is_paused:
                engine.reset()
                self._last_partial = ""
                silence_ms = 0
                continue

            chunk_ms = len(pcm) * 1000 // (SAMPLE_RATE * 2)
            rms = self._note_audio(pcm, chunk_ms)
            if rms >= self._voiced_threshold():
                if silence_ms > SILENCE_RESET_MS:
                    engine.reset()
                silence_ms = 0
                engine.feed(pcm)
            else:
                silence_ms += chunk_ms
                if silence_ms <= SILENCE_RESET_MS:
                    engine.feed(pcm)

            now = time.monotonic()
            if now - last_partial_at >= 0.25:
                last_partial_at = now
                engine.poll_partial()

    def _segment_capture_loop(self) -> None:
        capture = self._capture
        if capture is None:
            return
        pre_roll: "collections.deque" = collections.deque()
        pre_roll_target = PRE_ROLL_MS * BYTES_PER_MS
        min_bytes = MIN_SEGMENT_MS * BYTES_PER_MS
        max_bytes = self._max_segment_ms * BYTES_PER_MS

        segment = bytearray()
        pre_roll_bytes = 0
        voiced_bytes = 0
        silence_ms = 0
        in_segment = False
        segment_epoch = self._epoch
        segment_start = 0

        def close_segment() -> None:
            nonlocal in_segment, voiced_bytes, silence_ms
            if voiced_bytes >= min_bytes and segment:
                self._put_drop(self._segment_q, _AudioRequest(bytes(segment), segment_epoch, segment_start))
            segment.clear()
            in_segment = False
            voiced_bytes = 0
            silence_ms = 0

        while not self._stop.is_set():
            pcm = capture.read(timeout=0.2)
            if pcm is None:
                continue
            epoch = self._epoch
            if self.is_paused or segment_epoch != epoch:
                pre_roll.clear()
                pre_roll_bytes = 0
                segment.clear()
                in_segment = False
                voiced_bytes = 0
                silence_ms = 0
                segment_epoch = epoch
                continue

            chunk_ms = len(pcm) * 1000 // (SAMPLE_RATE * 2)
            rms = self._note_audio(pcm, chunk_ms)
            if rms >= self._voiced_threshold():
                if not in_segment:
                    in_segment = True
                    segment.clear()
                    voiced_bytes = 0
                    silence_ms = 0
                    elapsed = (time.monotonic() - self._session_start) * 1000 - pre_roll_bytes // BYTES_PER_MS
                    segment_start = max(0, int(elapsed))
                    for chunk in pre_roll:
                        segment.extend(chunk)
                    pre_roll.clear()
                    pre_roll_bytes = 0
                silence_ms = 0
                segment.extend(pcm)
                voiced_bytes += len(pcm)
                if len(segment) >= max_bytes:
                    close_segment()
            else:
                if in_segment:
                    silence_ms += chunk_ms
                    segment.extend(pcm)
                    if silence_ms >= SEGMENT_SILENCE_MS or len(segment) >= max_bytes:
                        close_segment()
                else:
                    pre_roll.append(pcm)
                    pre_roll_bytes += len(pcm)
                    while pre_roll_bytes > pre_roll_target and pre_roll:
                        pre_roll_bytes -= len(pre_roll.popleft())

    # ------------------------------------------------------------ 识别/翻译线程

    def _partial_worker(self) -> None:
        while not self._stop.is_set():
            try:
                request = self._partial_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._valid(request.epoch) or request.sequence != self._sequence:
                continue
            translated = ""
            if self._partial_translate and self._translation is not None:
                translated = self._translation.translate(request.raw) or ""
            if not self._valid(request.epoch) or request.sequence != self._sequence:
                continue
            self.bus.post(Partial(request.raw, translated))

    def _final_worker(self) -> None:
        while not self._stop.is_set():
            try:
                request = self._final_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._valid(request.epoch):
                continue
            translated = ""
            if self._translation is not None:
                translated = self._translation.translate(request.raw) or ""
            self._publish_final(request.raw, translated, request.epoch, request.elapsed_ms)

    def _segment_worker(self) -> None:
        transcriber = self._transcriber
        if transcriber is None:
            return
        consecutive_failures = 0
        while not self._stop.is_set():
            try:
                request = self._segment_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._valid(request.epoch):
                continue
            try:
                text = transcriber.transcribe(to_wav(request.pcm))
            except Exception as exc:
                consecutive_failures += 1
                if consecutive_failures == 1 or consecutive_failures % 3 == 0:
                    self._post_status(f"在线识别失败:{exc},请检查接口设置", running=True)
                continue
            consecutive_failures = 0
            if not text or not self._valid(request.epoch):
                continue
            translated = ""
            if self._translation is not None:
                translated = self._translation.translate(text) or ""
            self._publish_final(text, translated, request.epoch, request.elapsed_ms)

    def _publish_final(self, raw: str, translated: str, epoch: int, elapsed_ms: int) -> None:
        if not self._valid(epoch):
            return
        self._finals_count += 1
        try:
            self.history.add(
                SubtitleEntry(
                    session=self._session,
                    at=int(time.time() * 1000),
                    elapsed_ms=elapsed_ms,
                    raw=raw,
                    translated=translated,
                    language=self._language,
                )
            )
        except Exception as exc:
            self._post_status(f"字幕已识别,但历史保存失败:{exc}", running=True)
        if not self._valid(epoch):
            return
        self.bus.post(Final(raw, translated))

    # ------------------------------------------------------------ 异步回调

    def _on_partial_text(self, raw: str) -> None:
        if raw == self._last_partial or self.is_paused:
            return
        self._last_partial = raw
        self._sequence += 1
        request = _TextRequest(
            raw=raw,
            epoch=self._epoch,
            sequence=self._sequence,
            elapsed_ms=int((time.monotonic() - self._session_start) * 1000),
        )
        # 半句是「最新优先」:清掉旧的再放新的
        self._drain_queue(self._partial_q)
        self._put_drop(self._partial_q, request)

    def _on_final_text(self, raw: str) -> None:
        self._last_partial = ""
        if self.is_paused:
            return
        self._sequence += 1
        self._put_drop(
            self._final_q,
            _TextRequest(
                raw=raw,
                epoch=self._epoch,
                sequence=self._sequence,
                elapsed_ms=int((time.monotonic() - self._session_start) * 1000),
            ),
        )

    # ------------------------------------------------------------ 工具

    def _valid(self, epoch: int) -> bool:
        return not self._stop.is_set() and not self.is_paused and epoch == self._epoch

    def _voiced_threshold(self) -> float:
        return max(self._rms_threshold, self._noise_floor * 3.0)

    def _note_audio(self, pcm: bytes, chunk_ms: int) -> float:
        rms = compute_rms(pcm)
        self._last_rms = rms
        if rms < self._noise_floor * 2.5:
            self._noise_floor = self._noise_floor * 0.9 + rms * 0.1
        self._captured_ms += chunk_ms
        self._zero_since_ms = self._zero_since_ms + chunk_ms if rms < 5.0 else 0

        now = time.monotonic()
        if now - self._last_diag_at >= 1.0:
            self._last_diag_at = now
            self.bus.post(
                Diag(
                    level=int(rms),
                    finals=self._finals_count,
                    captured_sec=int(self._captured_ms / 1000),
                    translate_fails=self._translation.fail_count if self._translation else 0,
                )
            )
        if self._zero_since_ms >= 5000 and now - self._last_hint_at >= 20.0:
            self._last_hint_at = now
            message = (
                "还没捕获到任何声音:请确认视频正在播放、系统音量不为 0,"
                "并在「设置」里选对输出设备"
            )
            self._post_status(message, running=True)
            self.bus.post(Hint("⚠ 没抓到声音:确认视频在播、音量不为 0"))
        return rms

    @staticmethod
    def _put_drop(target_queue: "queue.Queue", item) -> None:
        while True:
            try:
                target_queue.put_nowait(item)
                return
            except queue.Full:
                try:
                    target_queue.get_nowait()
                except queue.Empty:
                    return

    @staticmethod
    def _drain_queue(target_queue: "queue.Queue") -> None:
        while True:
            try:
                target_queue.get_nowait()
            except queue.Empty:
                return

    def _drop_all(self) -> None:
        self._drain_queue(self._partial_q)
        self._drain_queue(self._final_q)
        self._drain_queue(self._segment_q)

    def _drain_all(self) -> None:
        self._drop_all()

    def _post_status(self, message: str, running: bool) -> None:
        self.bus.post(Status(message, running))
