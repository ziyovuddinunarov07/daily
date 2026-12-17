"""Unit tests for SQLite storage, sync merge semantics, streaks, and idempotency."""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from bot.models import SheetTask
from bot.storage import Storage


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.sqlite3"
        self.tz = ZoneInfo("Asia/Tashkent")
        self.storage = Storage(self.db_path, self.tz)
        self.storage.upsert_user(1001, username="tester", first_name="Ali")

    def tearDown(self) -> None:
        self.storage.close()
        self._tmp.cleanup()

    def test_sync_preserves_telegram_ticks_unless_sheet_changes(self) -> None:
        d = date(2026, 12, 16)
        initial = [
            SheetTask(d, 2, "Read 10 pages", "Learning", False),
            SheetTask(d, 3, "Workout 30m", "Health", True),
        ]
        synced = self.storage.sync_day_tasks(1001, d, initial)
        self.assertEqual(len(synced), 2)
        self.assertFalse(synced[0].done)
        self.assertTrue(synced[1].done)

        # User ticks task 1 inside Telegram
        toggled = self.storage.toggle_task(1001, synced[0].id)
        self.assertIsNotNone(toggled)
        assert toggled is not None
        self.assertTrue(toggled.done)

        # Subsequent Google Sheet sync still says FALSE -> Telegram tick MUST stay True
        resynced = self.storage.sync_day_tasks(1001, d, initial)
        self.assertTrue(resynced[0].done)
        self.assertTrue(resynced[1].done)

        # Now user manually unticks task 2 in Google Sheets (TRUE -> FALSE) -> updates locally
        sheet_changed = [
            SheetTask(d, 2, "Read 10 pages", "Learning", False),
            SheetTask(d, 3, "Workout 30m", "Health", False),
        ]
        resynced2 = self.storage.sync_day_tasks(1001, d, sheet_changed)
        self.assertTrue(resynced2[0].done)
        self.assertFalse(resynced2[1].done)

    def test_sync_handles_row_shifts_and_deletions(self) -> None:
        d = date(2026, 12, 16)
        tasks_v1 = [
            SheetTask(d, 2, "Task A", "", False),
            SheetTask(d, 3, "Task B", "", False),
        ]
        synced = self.storage.sync_day_tasks(1001, d, tasks_v1)
        self.storage.toggle_task(1001, synced[1].id)  # Task B is done

        # Task A removed, Task B shifted up to row 2, Task C added at row 3
        tasks_v2 = [
            SheetTask(d, 2, "Task B", "", False),
            SheetTask(d, 3, "Task C", "", False),
        ]
        synced2 = self.storage.sync_day_tasks(1001, d, tasks_v2)
        self.assertEqual([t.title for t in synced2], ["Task B", "Task C"])
        self.assertTrue(synced2[0].done)
        self.assertFalse(synced2[1].done)

    def test_notification_idempotency(self) -> None:
        self.assertFalse(self.storage.was_notified(1001, "hourly", "2026-12-16 12"))
        self.assertTrue(self.storage.mark_notified(1001, "hourly", "2026-12-16 12"))
        self.assertFalse(self.storage.mark_notified(1001, "hourly", "2026-12-16 12"))
        self.assertTrue(self.storage.was_notified(1001, "hourly", "2026-12-16 12"))

    def test_streak_and_totals(self) -> None:
        for offset, done in [(2, True), (1, True), (0, False)]:
            d = date(2026, 12, 14 + offset)
            self.storage.sync_day_tasks(
                1001,
                d,
                [SheetTask(d, 2, f"Task {offset}", "", done)],
            )
        streak, total_done, total_tasks = self.storage.get_streak_and_totals(
            1001, date(2026, 12, 16)
        )
        self.assertEqual(streak, 2)
        self.assertEqual(total_done, 2)
        self.assertEqual(total_tasks, 3)

    def test_default_active_window_and_news_cache_persistence(self) -> None:
        from datetime import datetime, timezone

        user = self.storage.get_user(1001)
        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.active_start_hour, 7)
        self.assertEqual(user.active_end_hour, 23)

        ts = datetime(2026, 12, 17, 8, 0, 0, tzinfo=timezone.utc)
        self.storage.set_news_cache("worldnews:en:world", '[{"title":"A"}]', ts)
        cached = self.storage.get_news_cache("worldnews:en:world")
        self.assertIsNotNone(cached)
        assert cached is not None
        payload, fetched_at = cached
        self.assertEqual(payload, '[{"title":"A"}]')
        self.assertEqual(fetched_at, ts)


if __name__ == "__main__":
    unittest.main()
