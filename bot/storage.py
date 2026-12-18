"""SQLite persistence layer for users, synced daily chores, stats, and notification logs."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bot.models import ChoreTask, DaySummary, SheetTask, UserSettings


class Storage:
    """Thread-safe SQLite storage for bot state, task ticks, and notification idempotency."""

    def __init__(self, db_path: Path, tz: ZoneInfo) -> None:
        self.db_path = db_path
        self.tz = tz
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA foreign_keys=ON;

                CREATE TABLE IF NOT EXISTS users (
                    chat_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    first_name TEXT NOT NULL DEFAULT '',
                    hourly_enabled INTEGER NOT NULL DEFAULT 1,
                    active_start_hour INTEGER NOT NULL DEFAULT 7,
                    active_end_hour INTEGER NOT NULL DEFAULT 23,
                    checkin_hour INTEGER NOT NULL DEFAULT 23,
                    checkin_minute INTEGER NOT NULL DEFAULT 30,
                    empty_day_mode TEXT NOT NULL DEFAULT 'once',
                    notify_when_all_done INTEGER NOT NULL DEFAULT 0,
                    snoozed_until TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    task_date TEXT NOT NULL,
                    sheet_row INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    done INTEGER NOT NULL DEFAULT 0,
                    sheet_done INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(chat_id) REFERENCES users(chat_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_chat_date
                    ON tasks(chat_id, task_date, is_active);

                CREATE TABLE IF NOT EXISTS notification_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    notif_type TEXT NOT NULL,
                    slot_key TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    UNIQUE(chat_id, notif_type, slot_key)
                );

                CREATE TABLE IF NOT EXISTS news_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS accountability_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    used_date TEXT NOT NULL,
                    sentence_idx INTEGER NOT NULL,
                    used_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_accountability_chat_date
                    ON accountability_history(chat_id, used_date, id);

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            version_row = self._conn.execute("PRAGMA user_version").fetchone()
            current_version = int(version_row[0]) if version_row else 0
            if current_version < 1:
                # Migrate legacy 00:00-23:59 default active window to 07:00-23:59
                self._conn.execute(
                    """
                    UPDATE users
                    SET active_start_hour = 7
                    WHERE active_start_hour = 0 AND active_end_hour = 23
                    """
                )
                self._conn.execute("PRAGMA user_version = 1")

    def _row_to_user(self, row: sqlite3.Row) -> UserSettings:
        snoozed_raw = row["snoozed_until"]
        snoozed_until = datetime.fromisoformat(snoozed_raw) if snoozed_raw else None
        return UserSettings(
            chat_id=int(row["chat_id"]),
            username=row["username"],
            first_name=row["first_name"],
            hourly_enabled=bool(row["hourly_enabled"]),
            active_start_hour=int(row["active_start_hour"]),
            active_end_hour=int(row["active_end_hour"]),
            checkin_hour=int(row["checkin_hour"]),
            checkin_minute=int(row["checkin_minute"]),
            empty_day_mode=row["empty_day_mode"],
            notify_when_all_done=bool(row["notify_when_all_done"]),
            snoozed_until=snoozed_until,
            is_active=bool(row["is_active"]),
        )

    def _row_to_task(self, row: sqlite3.Row) -> ChoreTask:
        return ChoreTask(
            id=int(row["id"]),
            chat_id=int(row["chat_id"]),
            task_date=date.fromisoformat(row["task_date"]),
            sheet_row=int(row["sheet_row"]),
            title=row["title"],
            category=row["category"],
            done=bool(row["done"]),
            sheet_done=bool(row["sheet_done"]),
            is_active=bool(row["is_active"]),
            updated_at=row["updated_at"],
        )

    def upsert_user(
        self,
        chat_id: int,
        *,
        username: str = "",
        first_name: str = "",
        default_checkin_hour: int = 23,
        default_checkin_minute: int = 30,
        default_start_hour: int = 7,
        default_end_hour: int = 23,
    ) -> UserSettings:
        now = self._now_iso()
        with self._conn:
            existing = self._conn.execute(
                "SELECT chat_id FROM users WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE users
                    SET username = ?, first_name = ?, is_active = 1, updated_at = ?
                    WHERE chat_id = ?
                    """,
                    (username, first_name, now, chat_id),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO users (
                        chat_id, username, first_name,
                        active_start_hour, active_end_hour,
                        checkin_hour, checkin_minute,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        username,
                        first_name,
                        default_start_hour,
                        default_end_hour,
                        default_checkin_hour,
                        default_checkin_minute,
                        now,
                        now,
                    ),
                )
        user = self.get_user(chat_id)
        assert user is not None
        return user

    def get_user(self, chat_id: int) -> UserSettings | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return self._row_to_user(row) if row else None

    def list_active_users(self) -> list[UserSettings]:
        rows = self._conn.execute(
            "SELECT * FROM users WHERE is_active = 1 ORDER BY created_at ASC"
        ).fetchall()
        return [self._row_to_user(r) for r in rows]

    def update_user_settings(self, chat_id: int, **updates: object) -> UserSettings:
        allowed_fields = {
            "hourly_enabled",
            "active_start_hour",
            "active_end_hour",
            "checkin_hour",
            "checkin_minute",
            "empty_day_mode",
            "notify_when_all_done",
            "snoozed_until",
            "is_active",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed_fields}
        if not filtered:
            user = self.get_user(chat_id)
            if user is None:
                raise KeyError(f"User {chat_id} not found")
            return user

        assignments: list[str] = []
        params: list[object] = []
        for key, value in filtered.items():
            if isinstance(value, bool):
                params.append(int(value))
            elif isinstance(value, datetime):
                params.append(value.isoformat(timespec="seconds"))
            else:
                params.append(value)
            assignments.append(f"{key} = ?")

        assignments.append("updated_at = ?")
        params.append(self._now_iso())
        params.append(chat_id)

        with self._conn:
            self._conn.execute(
                f"UPDATE users SET {', '.join(assignments)} WHERE chat_id = ?",
                params,
            )
        user = self.get_user(chat_id)
        assert user is not None
        return user

    def sync_day_tasks(
        self,
        chat_id: int,
        task_date: date,
        sheet_tasks: list[SheetTask],
        *,
        authoritative_sheet: bool = False,
    ) -> list[ChoreTask]:
        """Reconcile Google Sheet tasks for a date by exact row number."""
        date_str = task_date.isoformat()
        day_sheet_tasks = [t for t in sheet_tasks if t.task_date == task_date]
        now = self._now_iso()

        with self._conn:
            existing_rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = ? AND task_date = ?
                ORDER BY CASE WHEN sheet_row > 0 THEN 0 ELSE 1 END ASC, sheet_row ASC, id ASC
                """,
                (chat_id, date_str),
            ).fetchall()
            existing = [self._row_to_task(r) for r in existing_rows]

            by_row = {t.sheet_row: t for t in existing if t.sheet_row > 0}
            matched_ids: set[int] = set()

            # Build normalized title pool for fallback matching if rows shifted
            unmatched_by_title: dict[str, list[ChoreTask]] = {}
            for item in existing:
                unmatched_by_title.setdefault(item.title.strip().lower(), []).append(item)

            # First pass: prefer exact (sheet_row) match when title matches or row was reused in place
            assignments: list[tuple[SheetTask, ChoreTask | None]] = []
            pending_sheet: list[SheetTask] = []

            for st in day_sheet_tasks:
                candidate = by_row.get(st.row_number)
                if (
                    candidate is not None
                    and candidate.id not in matched_ids
                    and candidate.title.strip().lower() == st.title.strip().lower()
                ):
                    matched_ids.add(candidate.id)
                    assignments.append((st, candidate))
                else:
                    pending_sheet.append(st)

            # Second pass: match by title (handles inserted/shifted rows)
            still_pending: list[SheetTask] = []
            for st in pending_sheet:
                pool = [
                    c
                    for c in unmatched_by_title.get(st.title.strip().lower(), [])
                    if c.id not in matched_ids
                ]
                if pool:
                    candidate = pool[0]
                    matched_ids.add(candidate.id)
                    assignments.append((st, candidate))
                else:
                    still_pending.append(st)

            # Third pass: same row edited in place (title changed on that row)
            for st in still_pending:
                candidate = by_row.get(st.row_number)
                if candidate is not None and candidate.id not in matched_ids:
                    matched_ids.add(candidate.id)
                    assignments.append((st, candidate))
                else:
                    assignments.append((st, None))

            # Apply updates and inserts
            for st, match in assignments:
                if match is None:
                    self._conn.execute(
                        """
                        INSERT INTO tasks (
                            chat_id, task_date, sheet_row, title, category,
                            done, sheet_done, is_active, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                        """,
                        (
                            chat_id,
                            date_str,
                            st.row_number,
                            st.title,
                            st.category,
                            int(st.sheet_done),
                            int(st.sheet_done),
                            now,
                        ),
                    )
                else:
                    if authoritative_sheet:
                        new_done = st.sheet_done
                    else:
                        new_done = match.done
                        if st.sheet_done != match.sheet_done:
                            new_done = st.sheet_done
                    self._conn.execute(
                        """
                        UPDATE tasks
                        SET sheet_row = ?, title = ?, category = ?,
                            done = ?, sheet_done = ?, is_active = 1, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            st.row_number,
                            st.title,
                            st.category,
                            int(new_done),
                            int(st.sheet_done),
                            now,
                            match.id,
                        ),
                    )

            # Soft-deactivate rows cleared from the sheet (preserve unsynced local chores with sheet_row == 0)
            for item in existing:
                if item.id not in matched_ids and item.is_active and item.sheet_row > 0:
                    self._conn.execute(
                        "UPDATE tasks SET is_active = 0, updated_at = ? WHERE id = ?",
                        (now, item.id),
                    )

        return self.get_day_tasks(chat_id, task_date)

    def get_day_tasks(self, chat_id: int, task_date: date) -> list[ChoreTask]:
        rows = self._conn.execute(
            """
            SELECT * FROM tasks
            WHERE chat_id = ? AND task_date = ? AND is_active = 1
            ORDER BY CASE WHEN sheet_row > 0 THEN 0 ELSE 1 END ASC, sheet_row ASC, id ASC
            """,
            (chat_id, task_date.isoformat()),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def get_day_summary(self, chat_id: int, task_date: date) -> DaySummary:
        tasks = self.get_day_tasks(chat_id, task_date)
        completed = sum(1 for t in tasks if t.done)
        total = len(tasks)
        return DaySummary(
            task_date=task_date,
            total=total,
            completed=completed,
            pending=total - completed,
            tasks=tasks,
        )

    def get_task(self, chat_id: int, task_id: int) -> ChoreTask | None:
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE chat_id = ? AND id = ? AND is_active = 1",
            (chat_id, task_id),
        ).fetchone()
        return self._row_to_task(row) if row else None

    def toggle_task(self, chat_id: int, task_id: int) -> ChoreTask | None:
        task = self.get_task(chat_id, task_id)
        if task is None:
            return None
        new_done = not task.done
        with self._conn:
            self._conn.execute(
                "UPDATE tasks SET done = ?, updated_at = ? WHERE id = ? AND chat_id = ?",
                (int(new_done), self._now_iso(), task_id, chat_id),
            )
        return self.get_task(chat_id, task_id)

    def set_all_tasks_done(
        self, chat_id: int, task_date: date, *, done: bool = True
    ) -> list[ChoreTask]:
        with self._conn:
            self._conn.execute(
                """
                UPDATE tasks SET done = ?, updated_at = ?
                WHERE chat_id = ? AND task_date = ? AND is_active = 1
                """,
                (int(done), self._now_iso(), chat_id, task_date.isoformat()),
            )
        return self.get_day_tasks(chat_id, task_date)

    def add_task(
        self,
        chat_id: int,
        task_date: date,
        title: str,
        category: str = "",
        *,
        sheet_row: int = 0,
        done: bool = False,
    ) -> ChoreTask:
        """Create a new chore in SQLite (with sheet_row > 0 if already written to Google Sheets)."""
        now = self._now_iso()
        cleaned_title = title.strip()
        cleaned_cat = category.strip()
        sheet_done_val = int(done) if sheet_row > 0 else 0
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO tasks (
                    chat_id, task_date, sheet_row, title, category,
                    done, sheet_done, is_active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    chat_id,
                    task_date.isoformat(),
                    sheet_row,
                    cleaned_title,
                    cleaned_cat,
                    int(done),
                    sheet_done_val,
                    now,
                ),
            )
            task_id = int(cursor.lastrowid or 0)
        created = self.get_task(chat_id, task_id)
        assert created is not None
        return created

    def set_task_done_synced(
        self,
        chat_id: int,
        task_id: int,
        *,
        done: bool,
        sheet_row: int | None = None,
    ) -> ChoreTask | None:
        """Atomically persist confirmed done + sheet_done (and sheet_row) after Google Sheets write succeeds."""
        now = self._now_iso()
        with self._conn:
            if sheet_row is not None and sheet_row > 0:
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET done = ?, sheet_done = ?, sheet_row = ?, updated_at = ?
                    WHERE id = ? AND chat_id = ? AND is_active = 1
                    """,
                    (int(done), int(done), sheet_row, now, task_id, chat_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET done = ?, sheet_done = ?, updated_at = ?
                    WHERE id = ? AND chat_id = ? AND is_active = 1
                    """,
                    (int(done), int(done), now, task_id, chat_id),
                )
        return self.get_task(chat_id, task_id)

    def set_tasks_done_synced(
        self,
        chat_id: int,
        task_ids: list[int],
        *,
        done: bool,
        row_updates: dict[int, int] | None = None,
    ) -> None:
        """Atomically persist confirmed batch done + sheet_done states after batch Sheets write succeeds."""
        if not task_ids:
            return
        now = self._now_iso()
        with self._conn:
            for tid in task_ids:
                new_row = (row_updates or {}).get(tid)
                if new_row is not None and new_row > 0:
                    self._conn.execute(
                        """
                        UPDATE tasks
                        SET done = ?, sheet_done = ?, sheet_row = ?, updated_at = ?
                        WHERE id = ? AND chat_id = ? AND is_active = 1
                        """,
                        (int(done), int(done), new_row, now, tid, chat_id),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE tasks
                        SET done = ?, sheet_done = ?, updated_at = ?
                        WHERE id = ? AND chat_id = ? AND is_active = 1
                        """,
                        (int(done), int(done), now, tid, chat_id),
                    )

    def mark_task_sheet_synced(
        self,
        chat_id: int,
        task_id: int,
        *,
        done: bool,
        sheet_row: int | None = None,
    ) -> None:
        """Record that a task's checkbox (and optional row number) is now synced in Google Sheets."""
        now = self._now_iso()
        with self._conn:
            if sheet_row is not None and sheet_row > 0:
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET sheet_done = ?, sheet_row = ?, updated_at = ?
                    WHERE id = ? AND chat_id = ?
                    """,
                    (int(done), sheet_row, now, task_id, chat_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE tasks
                    SET sheet_done = ?, updated_at = ?
                    WHERE id = ? AND chat_id = ?
                    """,
                    (int(done), now, task_id, chat_id),
                )

    def mark_day_tasks_sheet_synced(
        self, chat_id: int, task_date: date, *, done: bool
    ) -> None:
        """Record that all sheet-backed tasks for task_date now match done in Google Sheets."""
        with self._conn:
            self._conn.execute(
                """
                UPDATE tasks
                SET sheet_done = ?, updated_at = ?
                WHERE chat_id = ? AND task_date = ? AND is_active = 1 AND sheet_row > 0
                """,
                (int(done), self._now_iso(), chat_id, task_date.isoformat()),
            )

    def list_unsynced_local_tasks(
        self, chat_id: int, task_date: date | None = None
    ) -> list[ChoreTask]:
        """Return active Telegram-added tasks (sheet_row == 0) not yet written to Google Sheets."""
        if task_date is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = ? AND task_date = ? AND is_active = 1 AND sheet_row = 0
                ORDER BY id ASC
                """,
                (chat_id, task_date.isoformat()),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = ? AND is_active = 1 AND sheet_row = 0
                ORDER BY task_date ASC, id ASC
                """,
                (chat_id,),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def list_pending_tick_sync_tasks(
        self, chat_id: int, task_date: date | None = None
    ) -> list[ChoreTask]:
        """Return sheet-backed tasks whose Telegram done state differs from sheet_done."""
        if task_date is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = ? AND task_date = ? AND is_active = 1
                  AND sheet_row > 0 AND done != sheet_done
                ORDER BY sheet_row ASC, id ASC
                """,
                (chat_id, task_date.isoformat()),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = ? AND is_active = 1 AND sheet_row > 0 AND done != sheet_done
                ORDER BY task_date ASC, sheet_row ASC, id ASC
                """,
                (chat_id,),
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def get_app_setting(self, key: str) -> str | None:
        """Retrieve a persisted bot-level setting (e.g. runtime Apps Script URL)."""
        row = self._conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (key,)
        ).fetchone()
        return str(row["value"]) if row else None

    def set_app_setting(self, key: str, value: str) -> None:
        """Persist a bot-level setting in SQLite."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, self._now_iso()),
            )

    def was_notified(self, chat_id: int, notif_type: str, slot_key: str) -> bool:
        row = self._conn.execute(
            """
            SELECT 1 FROM notification_log
            WHERE chat_id = ? AND notif_type = ? AND slot_key = ?
            """,
            (chat_id, notif_type, slot_key),
        ).fetchone()
        return row is not None

    def mark_notified(self, chat_id: int, notif_type: str, slot_key: str) -> bool:
        """Record notification atomically. Returns True if newly recorded, False if duplicate."""
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO notification_log (chat_id, notif_type, slot_key, sent_at)
                VALUES (?, ?, ?, ?)
                """,
                (chat_id, notif_type, slot_key, self._now_iso()),
            )
            return cursor.rowcount > 0

    def get_period_summaries(
        self, chat_id: int, end_date: date, days: int = 7
    ) -> list[DaySummary]:
        """Return DaySummary objects from oldest to newest for the trailing N days."""
        start_date = end_date - timedelta(days=days - 1)
        return [
            self.get_day_summary(chat_id, start_date + timedelta(days=offset))
            for offset in range(days)
        ]

    def get_streak_and_totals(self, chat_id: int, today: date) -> tuple[int, int, int]:
        """Return (current_streak_days, total_completed_tasks, total_tracked_tasks)."""
        rows = self._conn.execute(
            """
            SELECT task_date,
                   COUNT(*) AS total,
                   SUM(CASE WHEN done = 1 THEN 1 ELSE 0 END) AS completed
            FROM tasks
            WHERE chat_id = ? AND is_active = 1 AND task_date <= ?
            GROUP BY task_date
            ORDER BY task_date DESC
            """,
            (chat_id, today.isoformat()),
        ).fetchall()

        total_tasks = sum(int(r["total"]) for r in rows)
        total_completed = sum(int(r["completed"] or 0) for r in rows)

        by_date = {
            date.fromisoformat(r["task_date"]): (int(r["total"]), int(r["completed"] or 0))
            for r in rows
        }

        # Streak counts consecutive days with tasks where >= 1 task was completed
        # (and today doesn't break the streak if it's still in progress).
        streak = 0
        cursor = today
        if cursor in by_date:
            t_total, t_done = by_date[cursor]
            if t_total > 0 and t_done > 0:
                streak += 1
            cursor -= timedelta(days=1)
        else:
            cursor -= timedelta(days=1)

        while cursor in by_date:
            d_total, d_done = by_date[cursor]
            if d_total == 0:
                cursor -= timedelta(days=1)
                continue
            if d_done > 0:
                streak += 1
                cursor -= timedelta(days=1)
            else:
                break

        return streak, total_completed, total_tasks

    def get_news_cache(self, cache_key: str) -> tuple[str, datetime] | None:
        """Retrieve cached news JSON payload and fetch timestamp."""
        row = self._conn.execute(
            "SELECT payload_json, fetched_at FROM news_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        try:
            fetched_at = datetime.fromisoformat(row["fetched_at"])
        except ValueError:
            return None
        return row["payload_json"], fetched_at

    def set_news_cache(self, cache_key: str, payload_json: str, fetched_at: datetime) -> None:
        """Persist news JSON payload in SQLite cache."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO news_cache (cache_key, payload_json, fetched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, payload_json, fetched_at.isoformat(timespec="seconds")),
            )

    def get_accountability_history(
        self, chat_id: int, task_date: date
    ) -> tuple[set[int], int | None]:
        """Return (indices_used_on_task_date, most_recent_index_overall) for non-repeating accountability selection."""
        day_rows = self._conn.execute(
            "SELECT sentence_idx FROM accountability_history WHERE chat_id = ? AND used_date = ?",
            (chat_id, task_date.isoformat()),
        ).fetchall()
        used_today = {int(r["sentence_idx"]) for r in day_rows}

        last_row = self._conn.execute(
            "SELECT sentence_idx FROM accountability_history WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        last_idx = int(last_row["sentence_idx"]) if last_row is not None else None
        return used_today, last_idx

    def record_accountability_sentence(
        self, chat_id: int, task_date: date, sentence_idx: int
    ) -> None:
        """Persist a selected accountability sentence index and prune history older than 14 days."""
        cutoff_str = (task_date - timedelta(days=14)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO accountability_history (chat_id, used_date, sentence_idx, used_at)
                VALUES (?, ?, ?, ?)
                """,
                (chat_id, task_date.isoformat(), sentence_idx, self._now_iso()),
            )
            self._conn.execute(
                "DELETE FROM accountability_history WHERE used_date < ?",
                (cutoff_str,),
            )

    def clear_day_accountability_history(self, chat_id: int, task_date: date) -> None:
        """Reset today's sentence pool if every sentence in the collection has already been used today."""
        with self._conn:
            self._conn.execute(
                "DELETE FROM accountability_history WHERE chat_id = ? AND used_date = ?",
                (chat_id, task_date.isoformat()),
            )
