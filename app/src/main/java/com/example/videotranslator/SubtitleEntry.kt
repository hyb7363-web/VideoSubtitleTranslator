package com.example.videotranslator

data class SubtitleEntry(
    val id: Long = 0,
    val session: String,
    val at: Long,
    val elapsedMs: Long,
    val raw: String,
    val translated: String,
    val language: String,
    val favorite: Boolean = false,
)

data class HistoryFilter(val query: String = "", val session: String? = null, val favorites: Boolean = false)
