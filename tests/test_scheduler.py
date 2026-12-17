"""Async unit tests for hourly scheduling, 23:30 check-in, snooze, and wake recovery."""

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from bot.config import Config
from bot.models import SheetTask
from bot.scheduler import ChoreScheduler, is_hour_in_window
from bot.storage import Storage


class FakeSheets:
    def __init__(self, tasks_by_date: dict[date, list[SheetTask]]) -> None:
        self.tasks_by_date = tasks_by_date

    async def fetch_all_tasks(self, reference_date: date, *, force: bool = False) -> list[SheetTask]:
        result: list[SheetTask] = []
        for items in self.tasks_by_date.values():
            result.extend(items)
        return result


class FakeBot:
    def __init__(self, *, raise_forbidden: bool = False) -> None:
        self.sent: list[dict] = []
        self.raise_forbidden = raise_forbidden

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        if self.raise_forbidden:
            raise TelegramForbiddenError(
                method=SendMessage(chat_id=chat_id, text=text),
                message="Forbidden: bot was blocked by the user",
            )
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tz = ZoneInfo("Asia/Tashkent")
        self.config = Config(
            bot_token="123:test",
            sheet_url="https://docs.google.com/spreadsheets/d/12345678901234567890/edit",
            sheet_id="12345678901234567890",
            sheet_gid=None,
            timezone_name="Asia/Tashkent",
            tz=self.tz,
            checkin_hour=23,
            checkin_minute=30,
            database_path=Path(self._tmp.name) / "sched.sqlite3",
            allowed_chat_ids=frozenset(),
            telegram_proxy=None,
            force_ipv4=True,
            apps_script_url=None,
            apps_script_secret=None,
            log_level="INFO",
        )
        self.storage = Storage(self.config.database_path, self.tz)
        self.storage.upsert_user(555, username="ziyo", first_name="Ziyo")

        today = date(2026, 12, 16)
        self.sheets = FakeSheets(
            {
                today: [
                    SheetTask(today, 2, "Watch P9 lessons", "Learning", False),
                    SheetTask(today, 3, "Read MBA book", "Learning", False),
                ]
            }
        )
        self.bot = FakeBot()
        self.scheduler = ChoreScheduler(
            bot=self.bot,  # type: ignore[arg-type]
            config=self.config,
            storage=self.storage,
            sheets=self.sheets,  # type: ignore[arg-type]
        )

    def tearDown(self) -> None:
        self.storage.close()
        self._tmp.cleanup()

    def test_window_helper_supports_wrap(self) -> None:
        self.assertTrue(is_hour_in_window(14, 0, 23))
        self.assertFalse(is_hour_in_window(6, 7, 23))
        self.assertTrue(is_hour_in_window(1, 20, 2))
        self.assertFalse(is_hour_in_window(10, 20, 2))

    async def test_default_active_window_starts_at_0700_until_end_of_day(self) -> None:
        user = self.storage.get_user(555)
        self.assertIsNotNone(user)
        assert user is not None
        self.assertEqual(user.active_start_hour, 7)
        self.assertEqual(user.active_end_hour, 23)

        # 06:00 AM -> must stay silent
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 6, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 0)

        # 07:00 AM -> begins hourly push notifications
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 7, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)

        # 23:00 -> still active until end of day
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 23, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 2)

    async def test_hourly_fires_once_per_hour_and_respects_grace(self) -> None:
        t1 = datetime(2026, 12, 16, 12, 0, tzinfo=self.tz)
        await self.scheduler.evaluate_and_dispatch(t1)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("Watch P9 lessons", self.bot.sent[0]["text"])

        # Same hour re-evaluated -> must NOT duplicate
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 12, 2, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)

        # Past grace window (13:20) -> skips 13:00
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 13, 20, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)

        # Next hour at 14:00 -> fires again
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 14, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 2)

    async def test_checkin_fires_at_2330_and_recovers_after_midnight_wake(self) -> None:
        # Exact 23:30
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 23, 30, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("Daily Check-In", self.bot.sent[0]["text"])

        # Does not duplicate at 23:45
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 23, 45, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)

    async def test_checkin_recovers_if_missed_until_0015(self) -> None:
        # Suppose laptop woke up at 00:15 on Dec 17; Dec 16 check-in should still fire!
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 17, 0, 15, tzinfo=self.tz))
        # At 00:15: hourly grace is 10m so no 00:00 hourly; Dec 16 check-in fires!
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("16 December 2026", self.bot.sent[0]["text"])

    async def test_snooze_pauses_hourly_alerts_only_until_expiry(self) -> None:
        now = datetime(2026, 12, 16, 15, 0, tzinfo=self.tz)
        self.storage.update_user_settings(555, snoozed_until=now + timedelta(minutes=90))
        await self.scheduler.evaluate_and_dispatch(now)
        self.assertEqual(len(self.bot.sent), 0)

        # At 17:00 snooze has expired -> fires normally
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 17, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)

    async def test_blocked_user_is_deactivated(self) -> None:
        self.bot.raise_forbidden = True
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 16, 0, tzinfo=self.tz))
        user = self.storage.get_user(555)
        self.assertIsNotNone(user)
        assert user is not None
        self.assertFalse(user.is_active)

    async def test_empty_day_modes_and_all_done_suppression(self) -> None:
        # Empty day in 'once' mode sends once per day
        self.sheets.tasks_by_date.clear()
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 10, 0, tzinfo=self.tz))
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 11, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("No chores have been added for today yet", self.bot.sent[0]["text"])

        # Switch to 'hourly' -> sends every hour even when empty
        self.storage.update_user_settings(555, empty_day_mode="hourly")
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 12, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 2)

        # When tasks exist and all are done + notify_when_all_done=False -> stays quiet
        today = date(2026, 12, 16)
        self.sheets.tasks_by_date[today] = [SheetTask(today, 2, "Only task", "", True)]
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 13, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 2)

        # Enable notify_when_all_done=True -> congratulates on next hour
        self.storage.update_user_settings(555, notify_when_all_done=True)
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 14, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 3)
        self.assertIn("ALL TASKS COMPLETED", self.bot.sent[2]["text"])

    async def test_full_0700_to_2300_schedule_unique_sentences_completion_stop_and_next_day_reset(self) -> None:
        day1 = date(2026, 12, 16)
        day2 = date(2026, 12, 17)
        self.sheets.tasks_by_date[day2] = [
            SheetTask(day2, 10, "Day 2 fresh mission", "Work", False),
        ]
        # Mark Dec 15 evening check-in as already sent so 00:00 wake-recovery doesn't send Dec 15 check-in
        self.storage.mark_notified(555, "checkin", "2026-12-15")

        # Quiet overnight hours 00:00..06:00 -> zero hourly notifications
        for hr in range(0, 7):
            await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, hr, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 0)

        # 07:00..23:00 -> exactly 17 hourly notifications, each with a distinct accountability sentence
        for hr in range(7, 24):
            await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, hr, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 17)

        headers = []
        for msg in self.bot.sent:
            body = msg["text"]
            self.assertNotIn("Good Morning", body)
            self.assertNotIn("Hourly Focus", body)
            self.assertNotIn("━", body)
            lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
            headers.append(lines[0])
        self.assertEqual(len(set(headers)), 17)

        # 23:30 sends ONLY the 23:30 daily check-in (never an hourly notification)
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 16, 23, 30, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 18)
        self.assertIn("Daily Check-In", self.bot.sent[-1]["text"])

        # Between 23:30 and 07:00 next morning -> zero notifications of any kind
        for hr in range(0, 7):
            await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 17, hr, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 18)

        # Next day 07:00 -> loads Day 2 tasks cleanly, resets yesterday, does not show Day 1 tasks
        await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 17, 7, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 19)
        day2_msg = self.bot.sent[-1]["text"]
        self.assertIn("Day 2 fresh mission", day2_msg)
        self.assertNotIn("Watch P9 lessons", day2_msg)

        # Complete all Day 2 tasks before 08:00 -> stops remaining hourly reminders for Day 2
        day2_tasks = self.storage.get_day_tasks(555, day2)
        self.storage.set_all_tasks_done(555, day2, done=True)
        self.assertEqual(len(day2_tasks), 1)
        for hr in range(8, 24):
            await self.scheduler.evaluate_and_dispatch(datetime(2026, 12, 17, hr, 0, tzinfo=self.tz))
        self.assertEqual(len(self.bot.sent), 19)


if __name__ == "__main__":
    unittest.main()
