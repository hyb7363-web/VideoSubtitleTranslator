package com.example.videotranslator

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.IntentCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.concurrent.thread
import kotlin.math.sqrt

/**
 * 前台服务:通过 MediaProjection 抓取手机里其他应用正在播放的声音,
 * 识别(离线 Vosk / 在线 OpenAI 兼容转写接口)后翻译成中文,
 * 结果同时推送到悬浮字幕和应用内界面。
 *
 * 离线模式:音频 → Vosk 流式识别 → ML Kit 翻译
 * 在线模式:音频按“说话段”切分 → WAV 上传转写接口 → 翻译
 */
class CaptureService : Service() {

    companion object {
        const val EXTRA_RESULT_CODE = "resultCode"
        const val EXTRA_RESULT_DATA = "resultData"
        const val EXTRA_LANGUAGE = "language"
        const val ACTION_STOP = "com.example.videotranslator.action.STOP"
        const val ACTION_PAUSE = "com.example.videotranslator.action.PAUSE"
        const val ACTION_OVERLAY = "com.example.videotranslator.action.OVERLAY"

        @Volatile var isPaused = false
            private set

        // 设置项(与 MainActivity 共享的 SharedPreferences)
        const val PREFS_NAME = "settings"
        const val PREF_MODE = "mode"
        const val PREF_API_KEY = "api_key"
        const val PREF_BASE_URL = "base_url"
        const val PREF_MODEL = "model"
        const val PREF_ONLINE_TRANSLATE = "online_translate"
        const val PREF_LANGUAGE = "language"
        const val PREF_OVERLAY_ENABLED = "overlay_enabled"
        const val MODE_OFFLINE = "offline"
        const val MODE_ONLINE = "online"
        const val DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
        const val DEFAULT_MODEL = "whisper-large-v3"

        @Volatile
        var isRunning = false
            private set

        private const val TAG = "CaptureService"
        private const val CHANNEL_ID = "capture_channel"
        private const val NOTIFICATION_ID = 1001
        private const val SAMPLE_RATE = 16000

        /** 静音超过该时长则重置识别器上下文,减少对背景音乐的误识别 */
        private const val SILENCE_RESET_MS = 2000L

        /** 电平门限下限:实际门限 = max(该值, 噪声底 × 3),随音量自适应 */
        private const val RMS_MIN_THRESHOLD = 100.0

        // 在线模式的声音段切分参数(16kHz/16bit/单声道 = 32 字节/毫秒)
        private const val BYTES_PER_MS = 32
        private const val PRE_ROLL_MS = 240
        private const val SEGMENT_SILENCE_MS = 600L
        private const val MIN_SEGMENT_MS = 400
        private const val MAX_SEGMENT_MS = 20000
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val running = AtomicBoolean(false)
    private val startHandled = AtomicBoolean(false)
    private val prefs by lazy { getSharedPreferences(PREFS_NAME, MODE_PRIVATE) }

    private var mediaProjection: MediaProjection? = null
    private var asrEngine: AsrEngine? = null
    private var onlineTranscriber: OnlineTranscriber? = null
    private var translator: SubtitleTranslator? = null
    private var overlay: OverlayHelper? = null
    private var captureThread: Thread? = null
    private var audioRecordField: AudioRecord? = null
    private var language: String = "en"
    private var useOnlineTranslate: Boolean = false

    @Volatile
    private var paused = false

    private data class TextRequest(val raw: String, val epoch: Long, val sequence: Long, val elapsed: Long)
    private data class AudioRequest(val pcm: ByteArray, val epoch: Long, val elapsed: Long)
    private lateinit var partialRequests: Channel<TextRequest>
    private lateinit var finalRequests: Channel<TextRequest>
    private lateinit var segmentChannel: Channel<AudioRequest>
    private val epoch = AtomicLong(0)
    private val sequence = AtomicLong(0)
    private val resetRequested = AtomicBoolean(false)
    private var session = ""
    private var sessionStart = 0L
    private var originalOnly = false
    private var onlineFallback = false
    private var partialTranslate = true
    private var rmsThreshold = RMS_MIN_THRESHOLD
    private var maxSegmentMs = MAX_SEGMENT_MS
    private var lastPartial = ""

    // 诊断计数(capturedMs 等只在捕获线程读写;finals/translateFails 跨线程)
    @Volatile
    private var lastRms = 0.0

    @Volatile
    private var noiseFloor = 50.0

    @Volatile
    private var finalsCount = 0

    @Volatile
    private var translateFails = 0

    @Volatile
    private var mlkitReady = false
    private val preparing = AtomicBoolean(false)
    private var capturedMs = 0L
    private var zeroSinceMs = 0L
    private var lastDiagAt = 0L
    private var lastZeroHintAt = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent == null || intent.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent.action == ACTION_PAUSE || intent.action == ACTION_OVERLAY) {
            if (!startHandled.get()) { stopSelf(); return START_NOT_STICKY }
            if (intent.action == ACTION_PAUSE) togglePause() else updateOverlay()
            return START_NOT_STICKY
        }

        // 防止重复启动造成流水线初始化两次
        if (!startHandled.compareAndSet(false, true)) {
            Log.w(TAG, "服务已在启动过程中,忽略重复启动")
            return START_NOT_STICKY
        }

        language = intent.getStringExtra(EXTRA_LANGUAGE) ?: "en"
        isRunning = true
        originalOnly = prefs.getBoolean(AppSettings.ORIGINAL_ONLY, false)
        onlineFallback = prefs.getBoolean(AppSettings.ONLINE_FALLBACK, false)
        partialTranslate = prefs.getBoolean(AppSettings.PARTIAL_TRANSLATE, true)
        rmsThreshold = prefs.getInt(AppSettings.SENSITIVITY, 100).coerceIn(30, 500).toDouble()
        maxSegmentMs = prefs.getInt(AppSettings.SEGMENT_SECONDS, 8).coerceIn(3, 20) * 1000
        val onlineAsr = prefs.getString(PREF_MODE, MODE_OFFLINE) == MODE_ONLINE
        useOnlineTranslate = prefs.getBoolean(PREF_ONLINE_TRANSLATE, false)
        // Android 14+ 要求:必须先以前台服务(mediaProjection 类型)身份启动,才能 getMediaProjection
        startInForeground()

        val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, Int.MIN_VALUE)
        val resultData = IntentCompat.getParcelableExtra(intent, EXTRA_RESULT_DATA, Intent::class.java)
        if (resultCode == Int.MIN_VALUE || resultData == null) {
            postStatus("启动参数不完整,请回到应用重新开始", running = false)
            stopSelf()
            return START_NOT_STICKY
        }

        overlay = OverlayHelper(this, object : OverlayHelper.Commands {
            override fun onFontDelta(delta: Int) {
                if (overlay?.isCinemaShowing() == true) {
                    val newSize = (
                        prefs.getInt(OverlayHelper.PREF_CINEMA_FONT_SP, 34) + delta
                        ).coerceIn(20, 64)
                    prefs.edit().putInt(OverlayHelper.PREF_CINEMA_FONT_SP, newSize).apply()
                    overlay?.applyFontSize(newSize)
                } else {
                    val newSize = (
                        prefs.getInt(OverlayHelper.PREF_OVERLAY_FONT_SP, 20) + delta
                        ).coerceIn(14, 32)
                    prefs.edit().putInt(OverlayHelper.PREF_OVERLAY_FONT_SP, newSize).apply()
                    overlay?.applyFontSize(newSize)
                }
            }

            override fun onToggleCinema() {
                if (overlay?.isCinemaShowing() == true) overlay?.hideCinema()
                else overlay?.showCinema()
            }

            override fun onCycleDisplayMode() {
                val next = (
                    prefs.getInt(OverlayHelper.PREF_OVERLAY_MODE, OverlayHelper.MODE_BILINGUAL) + 1
                    ) % 3
                prefs.edit().putInt(OverlayHelper.PREF_OVERLAY_MODE, next).apply()
                overlay?.applyDisplayMode()
            }

            override fun onTogglePause() {
                togglePause()
            }

            override fun onStop() {
                postStatus("已通过悬浮窗停止", running = false)
                stopSelf()
            }
        })
        if (prefs.getBoolean(PREF_OVERLAY_ENABLED, true) && Settings.canDrawOverlays(this)) {
            overlay?.show()
        } else if (prefs.getBoolean(PREF_OVERLAY_ENABLED, true)) {
            postStatus("未开启悬浮窗权限,字幕暂只在应用内显示", running = true)
        }

        scope.launch {
            var engine: AsrEngine? = null
            try {
                if (onlineAsr) {
                    postStatus("在线识别模式:正在初始化…", running = true)
                    val apiKey = prefs.getString(PREF_API_KEY, "")?.trim().orEmpty()
                    if (apiKey.isEmpty()) error("在线识别需要 API Key,请回到主页填写")
                    onlineTranscriber = OnlineTranscriber(
                        baseUrl = prefs.getString(PREF_BASE_URL, DEFAULT_BASE_URL)?.trim()
                            ?: DEFAULT_BASE_URL,
                        apiKey = apiKey,
                        model = prefs.getString(PREF_MODEL, DEFAULT_MODEL)?.trim() ?: DEFAULT_MODEL,
                        language = language,
                    )
                } else {
                    postStatus("正在加载语音识别模型(首次约需数秒)…", running = true)
                    if (!ModelManager.isReady(this@CaptureService, language)) {
                        error("模型未下载,请先在主页下载")
                    }
                    // 取消初始化时也必须释放刚创建的本地模型。
                    withContext(Dispatchers.IO) {
                        val loaded = AsrEngine(
                            modelPath = ModelManager.modelDir(this@CaptureService, language).absolutePath,
                            sampleRate = SAMPLE_RATE, onPartial = ::onPartialText, onFinal = ::onFinalText)
                        try { ensureActive(); engine = loaded } catch (e: CancellationException) {
                            loaded.release(); throw e
                        }
                    }
                    asrEngine = engine
                }

                // 翻译引擎放后台准备,绝不阻塞声音捕获;模型就绪前字幕自动用在线翻译兜底
                translator =
                    if (useOnlineTranslate || language == "cn" || originalOnly) null else SubtitleTranslator(language)

                if (engine != null) {
                    partialRequests = Channel(Channel.CONFLATED)
                    // 翻译接口变慢时丢弃最旧句子，避免无限堆积占满内存。
                    finalRequests = Channel<TextRequest>(
                        capacity = 8,
                        onBufferOverflow = BufferOverflow.DROP_OLDEST,
                    )
                    launchPartialTranslator()
                    launchFinalTranslator()
                }
                // 每段在线音频最多约 640KB；限制排队数量，网络异常时保持可控内存占用。
                segmentChannel = Channel<AudioRequest>(
                    capacity = 3,
                    onBufferOverflow = BufferOverflow.DROP_OLDEST,
                )
                launchSegmentTranscriber()

                startCapture(resultCode, resultData, engine)

                if (!useOnlineTranslate && language != "cn" && !originalOnly) prepareTranslator()
                val minutes = prefs.getInt(AppSettings.STOP_MINUTES, 0).coerceIn(0, 240)
                if (minutes > 0) scope.launch {
                    delay(minutes * 60_000L)
                    postStatus("定时结束：已运行 $minutes 分钟", running = false)
                    stopSelf()
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.e(TAG, "初始化失败", e)
                postStatus("启动失败:${e.message ?: "未知错误"}", running = false)
                stopSelf()
            } finally {
                if (captureThread == null) {
                    engine?.release()
                    asrEngine = null
                }
            }
        }
        return START_NOT_STICKY
    }

    private fun togglePause() {
        paused = !paused
        isPaused = paused
        epoch.incrementAndGet()
        resetRequested.set(true)
        if (::partialRequests.isInitialized) while (partialRequests.tryReceive().isSuccess) { /* 清空旧半句 */ }
        if (::finalRequests.isInitialized) while (finalRequests.tryReceive().isSuccess) { /* 清空旧整句 */ }
        if (::segmentChannel.isInitialized) while (segmentChannel.tryReceive().isSuccess) { /* 清空旧音频 */ }
        overlay?.setPaused(paused)
        postStatus(if (paused) "已暂停字幕，点击继续恢复" else "已恢复字幕", true)
        startInForeground()
    }

    private fun updateOverlay() {
        if (prefs.getBoolean(PREF_OVERLAY_ENABLED, true) && Settings.canDrawOverlays(this)) {
            overlay?.hide()
            overlay?.show()
        } else overlay?.hide()
    }

    private fun startInForeground() {
        val notificationManager = getSystemService(NotificationManager::class.java)
        if (notificationManager.getNotificationChannel(CHANNEL_ID) == null) {
            notificationManager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "实时字幕翻译", NotificationManager.IMPORTANCE_LOW)
            )
        }

        val stopPending = PendingIntent.getService(
            this,
            1,
            Intent(this, CaptureService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val contentPending = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val notification: Notification = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_subtitle)
            .setContentTitle(if (paused) "实时字幕已暂停" else "实时字幕翻译运行中")
            .setContentText(
                if (language == "cn") "正在实时识别中文语音"
                else "正在翻译${langName()}语音,点击返回应用"
            )
            .setOngoing(true)
            .setContentIntent(contentPending)
            .addAction(0, if (paused) "继续" else "暂停", PendingIntent.getService(this, 2,
                Intent(this, CaptureService::class.java).setAction(ACTION_PAUSE),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .addAction(0, "停止翻译", stopPending)
            .build()

        ServiceCompat.startForeground(
            this,
            NOTIFICATION_ID,
            notification,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION,
        )
    }

    private fun startCapture(resultCode: Int, resultData: Intent, engine: AsrEngine?) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            error("录音权限未授权，请回到应用重新开始")
        }
        val projectionManager = getSystemService(MediaProjectionManager::class.java)
        val projection = projectionManager.getMediaProjection(resultCode, resultData)
        mediaProjection = projection
        projection.registerCallback(
            object : MediaProjection.Callback() {
                override fun onStop() {
                    if (!running.get()) return
                    postStatus("系统已结束音频捕获", running = false)
                    stopSelf()
                }
            },
            mainHandler,
        )

        // 只抓“正在播放媒体”类音频(视频/音乐),不抓通话等
        val captureConfig = AudioPlaybackCaptureConfiguration.Builder(projection)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()

        val audioFormat = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setSampleRate(SAMPLE_RATE)
            .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
            .build()

        val minBuffer = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        val record = AudioRecord.Builder()
            .setAudioFormat(audioFormat)
            .setAudioPlaybackCaptureConfig(captureConfig)
            .setBufferSizeInBytes(maxOf(minBuffer * 2, 16384))
            .build()

        if (record.state != AudioRecord.STATE_INITIALIZED) {
            record.release()
            error("无法初始化音频内录(播放方应用或系统限制了捕获)")
        }

        audioRecordField = record
        record.startRecording()
        sessionStart = SystemClock.elapsedRealtime()
        session = SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.CHINA).format(Date()) + " · " + langName()
        running.set(true)
        isRunning = true
        val modeText = if (engine != null) "离线识别" else "在线识别"
        val targetText = if (language == "cn") "中文原声字幕" else "中文翻译"
        postStatus("正在实时字幕($modeText):${langName()} → $targetText。现在切到视频应用播放即可", running = true)
        overlay?.setHint("等待语音中,去播放视频吧")

        captureThread = thread(name = "audio-capture") {
            try {
                if (engine != null) offlineCaptureLoop(record, engine) else segmentLoop(record)
            } catch (e: Exception) {
                if (running.get()) {
                    postStatus("音频捕获失败：${e.message}", false)
                    stopSelf()
                }
            } finally {
                runCatching { record.stop() }
                runCatching { record.release() }
                engine?.release()
            }
        }
    }

    /** 离线模式:持续喂数据给 Vosk */
    private fun offlineCaptureLoop(record: AudioRecord, engine: AsrEngine) {
        val buffer = ByteArray(4096) // 16kHz/16bit/单声道下约 128ms
        var silenceMs = 0L
        var lastPartialAt = 0L
        var consecutiveEmpty = 0

        while (running.get()) {
            val read = record.read(buffer, 0, buffer.size)
            if (!running.get()) break
            if (read <= 0) {
                if (read < 0 || ++consecutiveEmpty > 100) {
                    postStatus("音频捕获中断,正在停止", running = false)
                    stopSelf()
                    break
                }
                continue
            }
            consecutiveEmpty = 0
            if (resetRequested.getAndSet(false)) {
                engine.reset()
                lastPartial = ""
            }
            if (paused) {
                // 暂停:只排空音频,不做识别,恢复时重置上下文
                silenceMs = 0
                continue
            }

            // 能量门限(自适应):长时间静音时停止喂数据并在说话恢复时重置,
            // 降低把背景音乐识别成乱码的概率
            val chunkMs = read * 1000L / (SAMPLE_RATE * 2)
            noteAudio(computeRms(buffer, read), chunkMs)
            val rms = lastRms
            if (rms >= voicedThreshold()) {
                if (silenceMs > SILENCE_RESET_MS) engine.reset()
                silenceMs = 0
                engine.feed(buffer, read)
            } else {
                silenceMs += chunkMs
                if (silenceMs <= SILENCE_RESET_MS) engine.feed(buffer, read)
            }

            val now = SystemClock.elapsedRealtime()
            if (now - lastPartialAt >= 250) {
                lastPartialAt = now
                engine.pollPartial()
            }
        }
    }

    /** 在线模式:按“说话段”切分音频,每段包装成 WAV 后交给转写协程 */
    private fun segmentLoop(record: AudioRecord) {
        val buffer = ByteArray(4096)
        val preRoll = ArrayDeque<ByteArray>()
        val preRollTargetBytes = PRE_ROLL_MS * BYTES_PER_MS
        val minSegmentBytes = MIN_SEGMENT_MS * BYTES_PER_MS
        val maxSegmentBytes = maxSegmentMs * BYTES_PER_MS
        val segment = ByteArrayOutputStream()
        var preRollBytes = 0
        var voicedBytes = 0
        var silenceMs = 0L
        var inSegment = false
        var consecutiveEmpty = 0
        var segmentEpoch = epoch.get()
        var segmentStart = 0L

        fun closeSegment() {
            if (voicedBytes >= minSegmentBytes && segment.size() > 0) {
                segmentChannel.trySend(AudioRequest(segment.toByteArray(), segmentEpoch, segmentStart))
            }
            segment.reset()
            inSegment = false
            voicedBytes = 0
            silenceMs = 0
        }

        while (running.get()) {
            val read = record.read(buffer, 0, buffer.size)
            if (!running.get()) break
            if (read <= 0) {
                if (read < 0 || ++consecutiveEmpty > 100) {
                    postStatus("音频捕获中断,正在停止", running = false)
                    stopSelf()
                    break
                }
                continue
            }
            consecutiveEmpty = 0
            if (paused || segmentEpoch != epoch.get()) {
                // 暂停:丢弃累积中的声音段
                preRoll.clear()
                preRollBytes = 0
                segment.reset()
                inSegment = false
                voicedBytes = 0
                silenceMs = 0
                segmentEpoch = epoch.get()
                continue
            }

            val chunkMs = read * 1000L / (SAMPLE_RATE * 2)
            val rms = computeRms(buffer, read)
            noteAudio(rms, chunkMs)
            if (rms >= voicedThreshold()) {
                if (!inSegment) {
                    inSegment = true
                    segment.reset()
                    voicedBytes = 0
                    silenceMs = 0
                    segmentStart = (SystemClock.elapsedRealtime() - sessionStart - preRollBytes / BYTES_PER_MS).coerceAtLeast(0)
                    // 带上开口前的一小段,避免第一个字被切掉
                    for (chunk in preRoll) segment.write(chunk)
                    preRoll.clear()
                    preRollBytes = 0
                }
                silenceMs = 0
                segment.write(buffer, 0, read)
                voicedBytes += read
                if (segment.size() >= maxSegmentBytes) closeSegment()
            } else {
                if (inSegment) {
                    silenceMs += read * 1000L / (SAMPLE_RATE * 2)
                    segment.write(buffer, 0, read)
                    if (silenceMs >= SEGMENT_SILENCE_MS || segment.size() >= maxSegmentBytes) closeSegment()
                } else {
                    val chunk = buffer.copyOf(read)
                    preRoll.addLast(chunk)
                    preRollBytes += read
                    while (preRollBytes > preRollTargetBytes) {
                        preRollBytes -= preRoll.removeFirst().size
                    }
                }
            }
        }
    }

    /** 在线模式按捕获顺序处理；暂停前的请求即使返回也不再显示。 */
    private fun launchSegmentTranscriber() {
        scope.launch {
            var consecutiveFailures = 0
            for (request in segmentChannel) {
                if (!valid(request.epoch)) continue
                val transcriber = onlineTranscriber ?: break
                val text = try {
                    transcriber.transcribe(OnlineTranscriber.toWav(request.pcm))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (++consecutiveFailures == 1 || consecutiveFailures % 3 == 0) {
                        postStatus("在线识别失败：${e.message}，请检查接口设置", true)
                    }
                    continue
                }
                consecutiveFailures = 0
                if (text.isBlank() || !valid(request.epoch)) continue
                val translated = translateOrNull(text).orEmpty()
                publishFinal(text, translated, request.epoch, request.elapsed)
            }
        }
    }

    private fun valid(requestEpoch: Long): Boolean =
        running.get() && !paused && requestEpoch == epoch.get()

    private suspend fun publishFinal(raw: String, translated: String, requestEpoch: Long, elapsed: Long) {
        if (!valid(requestEpoch)) return
        finalsCount++
        try {
            HistoryRepository.get(this).add(SubtitleEntry(session = session, at = System.currentTimeMillis(),
                elapsedMs = elapsed, raw = raw, translated = translated, language = language))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            postStatus("字幕已识别，但历史保存失败：${e.message}", true)
        }
        if (!valid(requestEpoch)) return
        overlay?.update(raw, translated.ifBlank { raw })
        SubtitleBus.post(SubtitleEvent.Final(raw, translated))
    }

    private fun launchPartialTranslator() {
        scope.launch {
            for (request in partialRequests) {
                if (!valid(request.epoch) || request.sequence != sequence.get()) continue
                val translated = if (partialTranslate) translateOrNull(request.raw).orEmpty() else ""
                if (!valid(request.epoch) || request.sequence != sequence.get()) continue
                overlay?.update(request.raw, translated.ifBlank { request.raw })
                SubtitleBus.post(SubtitleEvent.Partial(request.raw, translated))
            }
        }
    }

    private fun launchFinalTranslator() {
        scope.launch {
            for (request in finalRequests) {
                if (!valid(request.epoch)) continue
                val translated = translateOrNull(request.raw).orEmpty()
                publishFinal(request.raw, translated, request.epoch, request.elapsed)
            }
        }
    }

    /** 离线模型在后台准备；超时重试，不把超时误当成服务取消。 */
    private fun prepareTranslator() {
        if (!preparing.compareAndSet(false, true)) return
        scope.launch {
            try {
                val currentTranslator = translator ?: return@launch
                while (true) {
                    try {
                        currentTranslator.ensureModel()
                        mlkitReady = true
                        overlay?.setHint(null)
                        postStatus("离线翻译引擎就绪", true)
                        break
                    } catch (e: Exception) {
                        if (e is CancellationException && e !is TimeoutCancellationException) throw e
                        mlkitReady = false
                        postStatus(if (onlineFallback) "翻译模型暂未就绪，已允许在线兜底；30 秒后重试"
                            else "翻译模型暂未就绪，先显示原文；30 秒后重试", true)
                        delay(30_000)
                    }
                }
            } finally {
                preparing.set(false)
            }
        }
    }

    private suspend fun translateOrNull(raw: String): String? {
        val cleaned = raw.trim()
        if (cleaned.isEmpty()) return null
        if (language == "cn" || originalOnly) return cleaned
        return try {
            val translated = when {
                useOnlineTranslate -> OnlineTranslator.translate(cleaned, language)
                mlkitReady -> {
                    try {
                        translator?.translate(cleaned)
                    } catch (e: Exception) {
                        if (e is CancellationException && e !is TimeoutCancellationException) throw e
                        mlkitReady = false
                        prepareTranslator()
                        if (onlineFallback) OnlineTranslator.translate(cleaned, language) else throw e
                    }
                }
                onlineFallback -> OnlineTranslator.translate(cleaned, language)
                else -> null
            }
            if (!translated.isNullOrBlank()) translateFails = 0
            translated
        } catch (e: Exception) {
            if (e is CancellationException && e !is TimeoutCancellationException) throw e
            translateFails++
            if (translateFails == 1 || translateFails % 10 == 0) {
                postStatus("翻译失败，已保留原文：${e.message}", true)
                overlay?.setHint("翻译暂不可用，显示原文")
            }
            null
        }
    }

    private fun onPartialText(raw: String) {
        if (raw == lastPartial || paused) return
        lastPartial = raw
        if (::partialRequests.isInitialized) partialRequests.trySend(
            TextRequest(raw, epoch.get(), sequence.incrementAndGet(), SystemClock.elapsedRealtime() - sessionStart))
    }

    private fun onFinalText(raw: String) {
        lastPartial = ""
        if (::finalRequests.isInitialized && !paused) finalRequests.trySend(
            TextRequest(raw, epoch.get(), sequence.incrementAndGet(), SystemClock.elapsedRealtime() - sessionStart))
    }

    private fun postStatus(message: String, running: Boolean) {
        SubtitleBus.post(SubtitleEvent.Status(message, running))
    }

    private fun langName(): String = when (language) {
        "ja" -> "日语"
        "cn" -> "中文"
        else -> "英语"
    }

    private fun computeRms(bytes: ByteArray, length: Int): Double {
        val sampleCount = length / 2
        if (sampleCount <= 0) return 0.0
        var sum = 0.0
        for (i in 0 until sampleCount) {
            // AudioRecord 返回 little-endian PCM；直接读取可避免每个音频块创建 ByteBuffer。
            val offset = i * 2
            val sample = (bytes[offset].toInt() and 0xff) or (bytes[offset + 1].toInt() shl 8)
            val v = sample.toShort().toDouble()
            sum += v * v
        }
        return sqrt(sum / sampleCount)
    }

    /** 当前“说话”判定门限:随环境噪声自适应,音量小的视频也能触发 */
    private fun voicedThreshold(): Double =
        maxOf(rmsThreshold, noiseFloor * 3.0)

    /** 捕获线程每读一块调用:累计统计、上报诊断、长时间零电平时给出可操作提示 */
    private fun noteAudio(rms: Double, chunkMs: Long) {
        lastRms = rms
        if (rms < noiseFloor * 2.5) noiseFloor = noiseFloor * 0.9 + rms * 0.1
        capturedMs += chunkMs
        if (rms < 5.0) zeroSinceMs += chunkMs else zeroSinceMs = 0

        val now = SystemClock.elapsedRealtime()
        if (now - lastDiagAt >= 1000) {
            lastDiagAt = now
            SubtitleBus.post(
                SubtitleEvent.Diag(
                    level = rms.toInt(),
                    finals = finalsCount,
                    capturedSec = (capturedMs / 1000).toInt(),
                    translateFails = translateFails,
                )
            )
        }
        if (zeroSinceMs >= 5000 && now - lastZeroHintAt >= 20000) {
            lastZeroHintAt = now
            val mediaPlaying = isMediaPlaying()
            if (mediaPlaying) {
                postStatus("检测到有应用在播放音频,但抓不到声音:该应用禁止被内录(DRM/隐私限制)。请换系统播放器、浏览器或 YouTube 测试", running = true)
                overlay?.setHint("⚠ 该应用禁止被内录,换个播放器试试(系统播放器/Chrome/YouTube)")
            } else {
                postStatus("还没捕获到任何声音:请确认视频正在播放、媒体音量不为 0", running = true)
                overlay?.setHint("⚠ 没抓到声音:确认视频在播、音量不为 0")
            }
        }
    }

    private fun isMediaPlaying(): Boolean = try {
        val usageList = getSystemService(AudioManager::class.java)
            .activePlaybackConfigurations
            .map { it.audioAttributes.usage }
        usageList.contains(AudioAttributes.USAGE_MEDIA) ||
            usageList.contains(AudioAttributes.USAGE_GAME) ||
            usageList.contains(AudioAttributes.USAGE_UNKNOWN)
    } catch (_: Exception) {
        false
    }

    override fun onDestroy() {
        running.set(false)
        isRunning = false
        isPaused = false
        epoch.incrementAndGet()
        startHandled.set(false)
        scope.cancel()
        // 先停止录音解除 read 阻塞；由捕获线程独占释放录音器和 Vosk，避免主线程等待和竞态。
        audioRecordField?.let { runCatching { it.stop() } }
        if (captureThread == null) audioRecordField?.let { runCatching { it.release() } }
        audioRecordField = null
        mediaProjection?.let { runCatching { it.stop() } }
        mediaProjection = null
        asrEngine = null
        onlineTranscriber = null
        translator?.close()
        translator = null
        overlay?.hide()
        overlay = null
        SubtitleBus.post(SubtitleEvent.Status("已停止", false))
        super.onDestroy()
    }
}
