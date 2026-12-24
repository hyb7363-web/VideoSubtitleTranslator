package com.example.videotranslator

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.withContext

/** 服务直接写入数据库，界面关闭或重建不会丢失历史；所有查询、写入在 IO 线程执行。 */
class HistoryRepository private constructor(context: Context) : SQLiteOpenHelper(
    context.applicationContext, "subtitles.db", null, 1,
) {
    private val revision = MutableStateFlow(0L)
    val changes = revision.asStateFlow()

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("""CREATE TABLE subtitles (id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT NOT NULL, at INTEGER NOT NULL, elapsed INTEGER NOT NULL,
            raw TEXT NOT NULL, translated TEXT NOT NULL, language TEXT NOT NULL,
            favorite INTEGER NOT NULL DEFAULT 0)""")
        db.execSQL("CREATE INDEX subtitle_session ON subtitles(session, id)")
        db.execSQL("CREATE INDEX subtitle_favorite ON subtitles(favorite, id)")
    }
    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    suspend fun add(entry: SubtitleEntry) = withContext(Dispatchers.IO) {
        val values = ContentValues().apply {
            put("session", entry.session); put("at", entry.at); put("elapsed", entry.elapsedMs)
            put("raw", entry.raw); put("translated", entry.translated); put("language", entry.language)
        }
        writableDatabase.insertOrThrow("subtitles", null, values)
        revision.update { it + 1 }
    }

    private fun selection(filter: HistoryFilter): Pair<String, Array<String>> {
        val conditions = mutableListOf("1=1")
        val args = mutableListOf<String>()
        filter.session?.let { conditions += "session=?"; args += it }
        if (filter.favorites) conditions += "favorite=1"
        if (filter.query.isNotBlank()) {
            conditions += "(instr(lower(raw),lower(?))>0 OR instr(lower(translated),lower(?))>0)"
            args += filter.query; args += filter.query
        }
        return conditions.joinToString(" AND ") to args.toTypedArray()
    }

    suspend fun query(filter: HistoryFilter, limit: Int = 100, offset: Int = 0, ascending: Boolean = false): List<SubtitleEntry> =
        withContext(Dispatchers.IO) {
            val (where, args) = selection(filter)
            readableDatabase.query("subtitles", null, where, args, null, null,
                "id ${if (ascending) "ASC" else "DESC"}", "${offset.coerceAtLeast(0)},${limit.coerceIn(1, 10001)}").use { cursor ->
                buildList {
                    while (cursor.moveToNext()) add(SubtitleEntry(
                        cursor.getLong(0), cursor.getString(1), cursor.getLong(2), cursor.getLong(3),
                        cursor.getString(4), cursor.getString(5), cursor.getString(6), cursor.getInt(7) == 1))
                }
            }
        }

    suspend fun count(filter: HistoryFilter): Long = withContext(Dispatchers.IO) {
        val (where, args) = selection(filter)
        readableDatabase.rawQuery("SELECT COUNT(*) FROM subtitles WHERE $where", args).use {
            it.moveToFirst(); it.getLong(0)
        }
    }

    suspend fun sessions(): List<String> = withContext(Dispatchers.IO) {
        readableDatabase.rawQuery("SELECT session FROM subtitles GROUP BY session ORDER BY MAX(id) DESC LIMIT 200", null).use {
            buildList { while (it.moveToNext()) add(it.getString(0)) }
        }
    }

    suspend fun update(entry: SubtitleEntry) = withContext(Dispatchers.IO) {
        writableDatabase.update("subtitles", ContentValues().apply {
            put("translated", entry.translated); put("favorite", if (entry.favorite) 1 else 0)
        }, "id=?", arrayOf(entry.id.toString()))
        revision.update { it + 1 }
    }

    suspend fun delete(id: Long) = withContext(Dispatchers.IO) {
        writableDatabase.delete("subtitles", "id=?", arrayOf(id.toString()))
        revision.update { it + 1 }
    }

    suspend fun clear(filter: HistoryFilter) = withContext(Dispatchers.IO) {
        val (where, args) = selection(filter)
        writableDatabase.delete("subtitles", where, args)
        revision.update { it + 1 }
    }

    companion object {
        @Volatile private var instance: HistoryRepository? = null
        fun get(context: Context): HistoryRepository = instance ?: synchronized(this) {
            instance ?: HistoryRepository(context).also { instance = it }
        }
    }
}
