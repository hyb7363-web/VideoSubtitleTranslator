"""字幕库(SQLite)。

对应 Android 版的 HistoryRepository.kt + SubtitleEntry.kt。
流水线直接写库,界面关闭或重建都不会丢历史。
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from .config import history_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session    TEXT    NOT NULL,
    at         INTEGER NOT NULL,
    elapsed    INTEGER NOT NULL,
    raw        TEXT    NOT NULL,
    translated TEXT    NOT NULL,
    language   TEXT    NOT NULL,
    favorite   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS subtitle_session ON subtitles(session, id);
CREATE INDEX IF NOT EXISTS subtitle_favorite ON subtitles(favorite, id);
"""


@dataclass
class SubtitleEntry:
    session: str
    at: int
    elapsed_ms: int
    raw: str
    translated: str
    language: str
    id: int = 0
    favorite: bool = False

    @property
    def text_pair(self) -> tuple:
        return self.raw, self.translated


@dataclass
class HistoryFilter:
    query: str = ""
    session: Optional[str] = None
    favorites: bool = False


class History:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._path = Path(db_path) if db_path else history_path()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # ---------- 写 ----------

    def add(self, entry: SubtitleEntry) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO subtitles(session, at, elapsed, raw, translated, language, favorite)"
                " VALUES(?,?,?,?,?,?,?)",
                (
                    entry.session,
                    entry.at,
                    entry.elapsed_ms,
                    entry.raw,
                    entry.translated,
                    entry.language,
                    1 if entry.favorite else 0,
                ),
            )
            self._conn.commit()
            entry.id = int(cursor.lastrowid or 0)
            return entry.id

    def update(self, entry: SubtitleEntry) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE subtitles SET translated=?, favorite=? WHERE id=?",
                (entry.translated, 1 if entry.favorite else 0, entry.id),
            )
            self._conn.commit()

    def set_favorite(self, entry_id: int, favorite: bool) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE subtitles SET favorite=? WHERE id=?", (1 if favorite else 0, entry_id)
            )
            self._conn.commit()

    def delete(self, entry_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM subtitles WHERE id=?", (entry_id,))
            self._conn.commit()

    def clear(self, flt: Optional[HistoryFilter] = None) -> int:
        where, args = self._selection(flt or HistoryFilter())
        with self._lock:
            cursor = self._conn.execute(f"DELETE FROM subtitles WHERE {where}", args)
            self._conn.commit()
            return int(cursor.rowcount or 0)

    # ---------- 读 ----------

    @staticmethod
    def _selection(flt: HistoryFilter) -> tuple:
        conditions = ["1=1"]
        args: List[str] = []
        if flt.session:
            conditions.append("session=?")
            args.append(flt.session)
        if flt.favorites:
            conditions.append("favorite=1")
        query = (flt.query or "").strip()
        if query:
            conditions.append("(instr(lower(raw),lower(?))>0 OR instr(lower(translated),lower(?))>0)")
            args.append(query)
            args.append(query)
        return " AND ".join(conditions), args

    def query(
        self,
        flt: Optional[HistoryFilter] = None,
        limit: int = 100,
        offset: int = 0,
        ascending: bool = False,
    ) -> List[SubtitleEntry]:
        where, args = self._selection(flt or HistoryFilter())
        order = "ASC" if ascending else "DESC"
        safe_limit = max(1, min(10001, int(limit)))
        safe_offset = max(0, int(offset))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM subtitles WHERE {where} ORDER BY id {order} LIMIT ? OFFSET ?",
                (*args, safe_limit, safe_offset),
            ).fetchall()
        return [_row_to_entry(row) for row in rows]

    def count(self, flt: Optional[HistoryFilter] = None) -> int:
        where, args = self._selection(flt or HistoryFilter())
        with self._lock:
            row = self._conn.execute(
                f"SELECT COUNT(*) AS n FROM subtitles WHERE {where}", args
            ).fetchone()
        return int(row["n"]) if row else 0

    def sessions(self, limit: int = 200) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT session FROM subtitles GROUP BY session ORDER BY MAX(id) DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [str(row["session"]) for row in rows]

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


def _row_to_entry(row: sqlite3.Row) -> SubtitleEntry:
    return SubtitleEntry(
        id=int(row["id"]),
        session=str(row["session"]),
        at=int(row["at"]),
        elapsed_ms=int(row["elapsed"]),
        raw=str(row["raw"]),
        translated=str(row["translated"]),
        language=str(row["language"]),
        favorite=bool(row["favorite"]),
    )
