"""SQLite 本地状态库：记录课程、课件/视频同步状态与增量去重元数据。"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pku_sync.config import APP_DATA_DIR


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class SyncDatabase:
    """线程安全的 SQLite 同步状态存储。"""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (APP_DATA_DIR / "sync_state.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS courses (
                    course_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    term TEXT NOT NULL,
                    url TEXT NOT NULL,
                    selected INTEGER DEFAULT 1,
                    last_synced_at TEXT
                );

                CREATE TABLE IF NOT EXISTS synced_items (
                    item_key TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL,
                    item_type TEXT NOT NULL, -- 'courseware' | 'video'
                    title TEXT NOT NULL,
                    section_path TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    local_path TEXT NOT NULL,
                    mp3_path TEXT,
                    file_size INTEGER DEFAULT 0,
                    etag TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_synced_course
                    ON synced_items(course_id, item_type);
                """
            )

    def upsert_course(
        self,
        course_id: str,
        name: str,
        term: str,
        url: str,
        selected: bool | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT selected FROM courses WHERE course_id = ?", (course_id,)
            ).fetchone()
            sel_val = (
                int(selected)
                if selected is not None
                else (existing["selected"] if existing else 1)
            )
            conn.execute(
                """
                INSERT INTO courses (course_id, name, term, url, selected)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(course_id) DO UPDATE SET
                    name = excluded.name,
                    term = excluded.term,
                    url = excluded.url,
                    selected = ?
                """,
                (course_id, name, term, url, sel_val, sel_val),
            )

    def list_courses(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM courses ORDER BY term DESC, name ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def set_course_selected(self, course_id: str, selected: bool) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE courses SET selected = ? WHERE course_id = ?",
                (int(selected), course_id),
            )

    def mark_course_synced(self, course_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE courses SET last_synced_at = ? WHERE course_id = ?",
                (_now_iso(), course_id),
            )

    def get_synced_item(self, item_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM synced_items WHERE item_key = ?", (item_key,)
            ).fetchone()
            return dict(row) if row else None

    def is_up_to_date(
        self,
        item_key: str,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> bool:
        """检查条目是否已完整下载且本地文件仍存在（视频条目兼容仅 MP4 / 仅 MP3 / 两者皆有）。"""
        record = self.get_synced_item(item_key)
        if not record or record.get("status") != "completed":
            return False

        local_str = (record.get("local_path") or "").strip()
        local_path = Path(local_str) if local_str else None
        has_local = bool(local_path and local_path.is_file() and local_path.stat().st_size > 0)

        mp3_str = (record.get("mp3_path") or "").strip()
        mp3_path = Path(mp3_str) if mp3_str else None
        has_mp3 = bool(mp3_path and mp3_path.is_file() and mp3_path.stat().st_size > 0)

        if record.get("item_type") == "video":
            return has_local or has_mp3

        if not has_local or local_path is None:
            return False

        if expected_etag and record.get("etag") and record["etag"] != expected_etag:
            return False
        if expected_size and expected_size > 0 and local_path.stat().st_size != expected_size:
            return False

        return True

    def upsert_synced_item(
        self,
        *,
        item_key: str,
        course_id: str,
        item_type: str,
        title: str,
        section_path: str,
        source_url: str,
        local_path: str,
        mp3_path: str | None = None,
        file_size: int = 0,
        etag: str = "",
        status: str = "completed",
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO synced_items (
                    item_key, course_id, item_type, title, section_path,
                    source_url, local_path, mp3_path, file_size, etag,
                    status, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    title = excluded.title,
                    section_path = excluded.section_path,
                    source_url = excluded.source_url,
                    local_path = CASE
                        WHEN excluded.local_path != '' THEN excluded.local_path
                        ELSE synced_items.local_path
                    END,
                    mp3_path = COALESCE(excluded.mp3_path, synced_items.mp3_path),
                    file_size = CASE
                        WHEN excluded.file_size > 0 THEN excluded.file_size
                        ELSE synced_items.file_size
                    END,
                    etag = excluded.etag,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    item_key,
                    course_id,
                    item_type,
                    title,
                    section_path,
                    source_url,
                    local_path,
                    mp3_path,
                    file_size,
                    etag,
                    status,
                    _now_iso(),
                ),
            )

    def list_course_items(self, course_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM synced_items
                WHERE course_id = ? AND status = 'completed'
                ORDER BY item_type ASC, section_path ASC, title ASC
                """,
                (course_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            courses_cnt = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
            files_cnt = conn.execute(
                "SELECT COUNT(*) FROM synced_items WHERE item_type='courseware' AND status='completed'"
            ).fetchone()[0]
            videos_cnt = conn.execute(
                "SELECT COUNT(*) FROM synced_items WHERE item_type='video' AND status='completed'"
            ).fetchone()[0]
            total_bytes = (
                conn.execute(
                    "SELECT COALESCE(SUM(file_size), 0) FROM synced_items WHERE status='completed'"
                ).fetchone()[0]
                or 0
            )
            return {
                "courses": courses_cnt,
                "courseware_count": files_cnt,
                "video_count": videos_cnt,
                "total_bytes": total_bytes,
            }
