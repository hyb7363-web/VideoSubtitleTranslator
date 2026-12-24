package com.example.videotranslator

import org.json.JSONObject
import org.vosk.LibVosk
import org.vosk.LogLevel
import org.vosk.Model
import org.vosk.Recognizer

/**
 * Vosk 离线流式语音识别封装。
 * feed/pollPartial 必须在创建它的同一线程(音频捕获线程)上调用。
 */
class AsrEngine(
    modelPath: String,
    sampleRate: Int,
    private val onPartial: (String) -> Unit,
    private val onFinal: (String) -> Unit,
) {

    companion object {
        init {
            LibVosk.setLogLevel(LogLevel.WARNINGS)
        }
    }

    private val model = Model(modelPath)
    private val recognizer = Recognizer(model, sampleRate.toFloat())

    /** 喂入一段 PCM 数据;返回 true 表示一句话已完整落下,会回调 onFinal */
    fun feed(data: ByteArray, length: Int) {
        if (recognizer.acceptWaveForm(data, length)) {
            val text = textOf(recognizer.result, "text")
            if (text.isNotBlank()) onFinal(text)
        }
    }

    /** 读取当前的半句识别结果 */
    fun pollPartial() {
        val text = textOf(recognizer.partialResult, "partial")
        if (text.isNotBlank()) onPartial(text)
    }

    /** 丢弃当前上下文(静音很久后重新开始) */
    fun reset() {
        recognizer.reset()
    }

    fun release() {
        runCatching { recognizer.close() }
        runCatching { model.close() }
    }

    private fun textOf(json: String, key: String): String =
        runCatching { JSONObject(json).optString(key).trim() }.getOrDefault("")
}
