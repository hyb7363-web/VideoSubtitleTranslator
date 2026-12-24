package com.example.videotranslator

import java.util.Locale

/** 字幕时间取自识别时刻，独立于网络翻译延迟；不是视频播放器的精确时间轴。 */
object SubtitleExporter {
    enum class Format(val extension: String, val mime: String) {
        TXT("txt", "text/plain"), SRT("srt", "application/x-subrip"),
        VTT("vtt", "text/vtt"), JSON("json", "application/json")
    }

    fun text(entry: SubtitleEntry, mode: Int): String = when (mode) {
        1 -> entry.translated.ifBlank { entry.raw }
        2 -> entry.raw
        else -> listOf(entry.raw, entry.translated).filter { it.isNotBlank() }.distinct().joinToString("\n")
    }

    fun export(entries: List<SubtitleEntry>, format: Format, mode: Int = 0, offsetMs: Long = 0): String {
        if (format == Format.TXT) return entries.joinToString("\n\n") { text(it, mode) }
        if (format == Format.JSON) return entries.joinToString(",\n", "[\n", "\n]") {
            """{"id":${it.id},"session":${quote(it.session)},"at":${it.at},"elapsedMs":${it.elapsedMs},"language":${quote(it.language)},"raw":${quote(it.raw)},"translated":${quote(it.translated)},"favorite":${it.favorite}}"""
        }
        require(entries.map { it.session }.distinct().size <= 1) { "时间轴导出请选择单个会话" }
        val sorted = entries.sortedBy { it.elapsedMs }
        return buildString {
            if (format == Format.VTT) append("WEBVTT\n\n")
            var previousEnd = 0L
            sorted.forEachIndexed { index, entry ->
                val start = maxOf(previousEnd, (entry.elapsedMs + offsetMs).coerceAtLeast(0))
                val next = sorted.getOrNull(index + 1)?.elapsedMs?.plus(offsetMs)
                val end = minOf(start + 4000, next ?: start + 3000).coerceAtLeast(start + 1)
                previousEnd = end
                append(index + 1).append('\n')
                append(time(start, format == Format.VTT)).append(" --> ")
                append(time(end, format == Format.VTT)).append('\n')
                append(text(entry, mode).replace("\r", "").replace("\n\n", "\n")).append("\n\n")
            }
        }
    }

    fun time(ms: Long, vtt: Boolean = false): String {
        val t = ms.coerceAtLeast(0)
        return String.format(Locale.US, "%02d:%02d:%02d%s%03d", t / 3600000,
            t / 60000 % 60, t / 1000 % 60, if (vtt) "." else ",", t % 1000)
    }

    private fun quote(value: String): String = buildString {
        append('"')
        value.forEach { c ->
            when (c) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (c < ' ') append(String.format(Locale.US, "\\u%04x", c.code)) else append(c)
            }
        }
        append('"')
    }
}
