package com.example.videotranslator

import com.google.mlkit.nl.translate.TranslateLanguage
import com.google.mlkit.nl.translate.Translation
import com.google.mlkit.nl.translate.TranslatorOptions
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeout
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/** ML Kit 离线文本翻译(英/日 → 简体中文) */
class SubtitleTranslator(sourceLang: String) {

    private val translator = Translation.getClient(
        TranslatorOptions.Builder()
            .setSourceLanguage(
                if (sourceLang == "ja") TranslateLanguage.JAPANESE else TranslateLanguage.ENGLISH
            )
            .setTargetLanguage(TranslateLanguage.CHINESE)
            .build()
    )

    /**
     * 首次使用会下载约 30MB 的翻译模型,之后离线可用。
     * 加 60 秒超时:网络不通时不至于无限挂起,由上层决定重试。
     */
    suspend fun ensureModel(): Unit = withTimeout(60_000) {
        suspendCancellableCoroutine { cont ->
            val task = translator.downloadModelIfNeeded()
            cont.invokeOnCancellation { /* ML Kit 任务无法取消,忽略 */ }
            task.addOnSuccessListener { if (cont.isActive) cont.resume(Unit) }
            task.addOnFailureListener { if (cont.isActive) cont.resumeWithException(it) }
        }
    }

    suspend fun translate(text: String): String = withTimeout(20_000) {
        suspendCancellableCoroutine { cont ->
            val task = translator.translate(text)
            cont.invokeOnCancellation { /* ML Kit 任务无法取消,忽略 */ }
            task.addOnSuccessListener { if (cont.isActive) cont.resume(it) }
            task.addOnFailureListener { if (cont.isActive) cont.resumeWithException(it) }
        }
    }

    fun close() {
        translator.close()
    }
}
