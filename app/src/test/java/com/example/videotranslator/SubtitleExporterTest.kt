package com.example.videotranslator

import org.junit.Assert.*
import org.junit.Test

class SubtitleExporterTest {
    private fun entry(ms: Long, raw: String = "hello", translated: String = "你好", session: String = "one") =
        SubtitleEntry(session = session, at = 100, elapsedMs = ms, raw = raw, translated = translated, language = "en")

    @Test fun bilingualDeduplicatesChineseAndFallsBackToOriginal() {
        assertEquals("你好", SubtitleExporter.text(entry(0, "你好", "你好"), 0))
        assertEquals("hello", SubtitleExporter.text(entry(0, translated = ""), 1))
        assertEquals("hello", SubtitleExporter.text(entry(0), 2))
    }

    @Test fun srtOrdersByCaptureTimeAndCapsLongSilences() {
        val srt = SubtitleExporter.export(listOf(entry(20000, "later"), entry(1000)), SubtitleExporter.Format.SRT)
        assertTrue(srt.startsWith("1\n00:00:01,000 --> 00:00:05,000\nhello\n你好"))
        assertTrue(srt.contains("2\n00:00:20,000 --> 00:00:23,000\nlater"))
    }

    @Test fun negativeOffsetAndDuplicateTimesNeverProduceZeroOrNegativeDuration() {
        val srt = SubtitleExporter.export(listOf(entry(0), entry(0)), SubtitleExporter.Format.SRT, offsetMs = -500)
        assertTrue(srt.contains("00:00:00,000 --> 00:00:00,001"))
        assertTrue(srt.contains("00:00:00,001 --> 00:00:03,001"))
    }

    @Test fun vttUsesHeaderAndDotMilliseconds() {
        val vtt = SubtitleExporter.export(listOf(entry(1123)), SubtitleExporter.Format.VTT)
        assertTrue(vtt.startsWith("WEBVTT\n\n1\n00:00:01.123 --> 00:00:04.123"))
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsMixedSessionTimeline() {
        SubtitleExporter.export(listOf(entry(0), entry(1000, session = "two")), SubtitleExporter.Format.SRT)
    }

    @Test fun jsonEscapesQuotesBackslashesAndControlCharacters() {
        val json = SubtitleExporter.export(listOf(entry(10, "a\"b\\c\n\t\u0001")), SubtitleExporter.Format.JSON)
        assertTrue(json.contains("\"raw\":\"a\\\"b\\\\c\\n\\t\\u0001\""))
        assertTrue(json.contains("\"elapsedMs\":10"))
        assertTrue(json.contains("\"favorite\":false"))
    }

    @Test fun handlesEmptyExportsAndHourBoundaries() {
        assertEquals("", SubtitleExporter.export(emptyList(), SubtitleExporter.Format.SRT))
        assertEquals("WEBVTT\n\n", SubtitleExporter.export(emptyList(), SubtitleExporter.Format.VTT))
        assertEquals("01:00:00,001", SubtitleExporter.time(3600001))
    }
}
