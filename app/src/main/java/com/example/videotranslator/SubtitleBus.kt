package com.example.videotranslator

import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow

/** 应用内事件总线:服务把字幕/状态推给界面 */
sealed interface SubtitleEvent {
    /** 半句识别结果(实时预览) */
    data class Partial(val raw: String, val translated: String) : SubtitleEvent

    /** 一句识别完成的结果(进入历史) */
    data class Final(val raw: String, val translated: String) : SubtitleEvent

    /** 流水线状态变化 */
    data class Status(val message: String, val running: Boolean) : SubtitleEvent

    /** 每秒一次的运行诊断:电平、已出字幕数、已监听秒数、翻译失败数 */
    data class Diag(
        val level: Int,
        val finals: Int,
        val capturedSec: Int,
        val translateFails: Int,
    ) : SubtitleEvent

    data class Error(val message: String) : SubtitleEvent
}

object SubtitleBus {

    private val _events = MutableSharedFlow<SubtitleEvent>(
        replay = 0,
        extraBufferCapacity = 128,
        onBufferOverflow = BufferOverflow.DROP_OLDEST,
    )

    val events: SharedFlow<SubtitleEvent> = _events

    fun post(event: SubtitleEvent) {
        _events.tryEmit(event)
    }
}
