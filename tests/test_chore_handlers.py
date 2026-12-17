"""End-to-end handler tests for hourly accountability buttons, persistence, snooze, and existing commands."""

from __future__ import annotations

from datetime import date, datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from bot.config import Config
from bot.formatter import format_hourly_briefing, pick_hourly_push_sentence
from bot.handlers.chores import cmd_checkin, cmd_stats, cmd_today, on_chore_callback, on_notify_callback
from bot.handlers.common import cmd_help, cmd_start
from bot.handlers.settings import cmd_settings
from bot.keyboards import ChoreCb, NotifyCb, hourly_briefing_keyboard
from bot.models import DaySummary, SheetTask
from bot.services import sync_user_day
from bot.storage import Storage


class _FakeMessage:
    def __init__(self, chat_id: int = 888, text: str = "") -> None:
        self.chat = SimpleNamespace(id=chat_id)
        self.from_user = SimpleNamespace(id=chat_id, first_name="Ziyo", username="ziyo")
        self.text = text
        self.answered: list[dict] = []
        self.edited: list[dict] = []
        self.reply_markup = None

    async def answer(self, text: str, reply_markup=None, disable_web_page_preview: bool = True) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.answered.append({"text": text, "reply_markup": reply_markup})

    async def edit_text(self, text: str, reply_markup=None, disable_web_page_preview: bool = True) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.edited.append({"text": text, "reply_markup": reply_markup})


class _FakeCallback:
    def __init__(self, message: _FakeMessage) -> None:
        self.message = message
        self.from_user = message.from_user
        self.toasts: list[str | None] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.toasts.append(text)


class _FakeSheets:
    def __init__(self, tasks: list[SheetTask]) -> None:
        self.tasks = list(tasks)

    async def fetch_all_tasks(self, reference_date: date, *, force: bool = False) -> list[SheetTask]:
        return list(self.tasks)

    async def push_task_done(self, **kwargs) -> bool:
        return False


class ChoreHandlerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tz = ZoneInfo("Asia/Tashkent")
        self.db_path = Path(self._tmp.name) / "handlers.sqlite3"
        self.storage = Storage(self.db_path, self.tz)
        self.storage.upsert_user(888, username="ziyo", first_name="Ziyo")
        self.doc_url = "https://docs.google.com/spreadsheets/d/1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A/edit?usp=sharing"
        self.config = Config(
            bot_token="123:test",
            sheet_url=self.doc_url,
            sheet_id="1pQ2OwlNzLcW_gwh1IdKOMnhymt7m1xwp4vISUKY5m3A",
            sheet_gid=None,
            timezone_name="Asia/Tashkent",
            tz=self.tz,
            checkin_hour=23,
            checkin_minute=30,
            database_path=self.db_path,
            allowed_chat_ids=frozenset(),
            telegram_proxy=None,
            force_ipv4=True,
            apps_script_url=None,
            apps_script_secret=None,
            log_level="INFO",
        )
        self.today = datetime.now(self.tz).date()
        self.sheets = _FakeSheets(
            [
                SheetTask(self.today, 2, "Read MBA book — 10 pages", "Learning", False),
                SheetTask(self.today, 3, "Typing lesson — make a one-day plan", "Skill", False),
            ]
        )

    def tearDown(self) -> None:
        self.storage.close()
        self._tmp.cleanup()

    async def test_hourly_tick_refresh_snooze_restart_persistence_and_existing_commands(self) -> None:
        sync_res = await sync_user_day(self.sheets, self.storage, 888, self.today, force=True)
        type_checked_sheets = self.sheets  # type: ignore[assignment]
        summary = DaySummary(self.today, 2, 0, 2, sync_res.tasks)
        push = pick_hourly_push_sentence(chat_id=888, task_date=self.today, storage=self.storage)
        initial_html = format_hourly_briefing(summary, push_sentence=push)
        initial_kb = hourly_briefing_keyboard(
            self.today, has_tasks=True, sheet_url=self.config.sheet_edit_url
        )

        # Simulate Telegram plain-text view on incoming callback message
        plain_text = initial_html.replace("<b>", "").replace("</b>", "")
        msg = _FakeMessage(chat_id=888, text=plain_text)
        msg.reply_markup = initial_kb
        cb = _FakeCallback(msg)
        d_str = self.today.strftime("%Y%m%d")

        # 1. Tap "✅ Tick / Check Off" -> expands task selector in-place
        await on_chore_callback(
            cb,  # type: ignore[arg-type]
            ChoreCb(act="pick", d=d_str, v="h"),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        picker_labels = [btn.text for row in msg.reply_markup.inline_keyboard for btn in row]
        self.assertTrue(any("Read MBA book" in lbl for lbl in picker_labels))
        self.assertIn("📄 Open Google Docs", picker_labels)

        # 2. Tick task 1 -> updates ⬜️ to ✅, updates progress to 50% COMPLETED (1/2)
        first_task_id = sync_res.tasks[0].id
        await on_chore_callback(
            cb,  # type: ignore[arg-type]
            ChoreCb(act="tog", tid=first_task_id, d=d_str, v="hp"),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        self.assertIn("50% COMPLETED (1/2)", msg.text)
        self.assertIn("YOUR TASKS — 1 REMAINING", msg.text)
        self.assertIn("1. ✅ Read MBA book — 10 pages", msg.text)

        # 3. Tap "🔄 Refresh" after adding a 3rd task in Google Docs -> preserves task 1 completion!
        self.sheets.tasks.append(
            SheetTask(self.today, 4, "Independent statistics assignment", "Math", False)
        )
        await on_chore_callback(
            cb,  # type: ignore[arg-type]
            ChoreCb(act="sync", d=d_str, v="hp"),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        self.assertIn("33% COMPLETED (1/3)", msg.text)
        self.assertIn("1. ✅ Read MBA book — 10 pages", msg.text)
        self.assertIn("Independent statistics assignment", msg.text)

        # 4. Simulate full bot restart by opening a brand-new Storage connection on the same SQLite DB
        restarted_storage = Storage(self.db_path, self.tz)
        try:
            persisted = restarted_storage.get_day_summary(888, self.today)
            self.assertEqual(persisted.completed, 1)
            self.assertEqual(persisted.total, 3)
            self.assertTrue(persisted.tasks[0].done)
        finally:
            restarted_storage.close()

        # 5. Complete all tasks -> shows special completion banner
        await on_chore_callback(
            cb,  # type: ignore[arg-type]
            ChoreCb(act="all", d=d_str, v="hp"),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        self.assertIn("🏆 <b>ALL TASKS COMPLETED!</b>", msg.text)
        self.assertIn("🔥 <b>Excellent work! You kept your promises to yourself.</b>", msg.text)

        # 6. Tap "🔕 Snooze 2h" -> sets snoozed_until cleanly
        await on_notify_callback(
            cb,  # type: ignore[arg-type]
            NotifyCb(act="snz2", d=d_str),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        user_after_snooze = self.storage.get_user(888)
        assert user_after_snooze is not None
        self.assertIsNotNone(user_after_snooze.snoozed_until)

        # 7. Existing bot commands (/start, /today, /checkin, /stats, /settings, /help) continue working
        cmd_msg = _FakeMessage(chat_id=888)
        await cmd_start(cmd_msg, self.config, self.storage, type_checked_sheets)  # type: ignore[arg-type]
        await cmd_today(cmd_msg, self.config, self.storage, type_checked_sheets)  # type: ignore[arg-type]
        await cmd_checkin(cmd_msg, self.config, self.storage, type_checked_sheets)  # type: ignore[arg-type]
        await cmd_stats(cmd_msg, self.config, self.storage, type_checked_sheets)  # type: ignore[arg-type]
        await cmd_settings(cmd_msg, self.config, self.storage)  # type: ignore[arg-type]
        await cmd_help(cmd_msg, self.config, self.storage)  # type: ignore[arg-type]
        self.assertGreaterEqual(len(cmd_msg.answered), 7)


if __name__ == "__main__":
    unittest.main()
