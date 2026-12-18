"""End-to-end handler tests for hourly accountability buttons, persistence, snooze, and existing commands."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from bot.config import Config
from bot.formatter import ICON_DONE, ICON_PENDING, format_hourly_briefing, pick_hourly_push_sentence
from bot.handlers.chores import (
    BTN_ADD,
    clear_pending_add,
    cmd_add,
    cmd_checkin,
    cmd_stats,
    cmd_today,
    on_chore_callback,
    on_notify_callback,
    on_pending_add_chore_text,
)
from bot.handlers.common import cmd_connect, cmd_help, cmd_start, on_apps_script_url_pasted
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
    def __init__(self, tasks: list[SheetTask], *, writeback: bool = True) -> None:
        self.tasks = list(tasks)
        self.apps_script_url: str | None = (
            "https://script.google.com/macros/s/fake_webhook_123/exec" if writeback else None
        )
        self.apps_script_secret: str | None = None
        self.toggled_log: list[dict] = []
        self.added_log: list[tuple[date, list[tuple[str, str]]]] = []

    @property
    def has_writeback(self) -> bool:
        return bool(self.apps_script_url)

    def configure_writeback(self, url: str | None, secret: str | None = None) -> None:
        self.apps_script_url = (url or "").strip() or None
        if secret is not None:
            self.apps_script_secret = secret

    async def ping_writeback(self) -> tuple[bool, str]:
        if not self.apps_script_url:
            return False, "Not configured"
        return True, "Daily Chores Sheet (Daily Chores)"

    async def fetch_all_tasks(self, reference_date: date, *, force: bool = False) -> list[SheetTask]:
        return list(self.tasks)

    async def push_task_done(self, **kwargs) -> bool:
        if not self.has_writeback:
            return False
        self.toggled_log.append(kwargs)
        row_num = kwargs.get("row_number")
        title = str(kwargs.get("title") or "").strip().lower()
        done = bool(kwargs.get("done"))
        for idx, st in enumerate(self.tasks):
            if st.row_number == row_num or st.title.strip().lower() == title:
                self.tasks[idx] = SheetTask(
                    st.task_date, st.row_number, st.title, st.category, done
                )
                return True
        return False

    async def push_set_all_done(self, *, task_date: date, tasks, done: bool) -> bool:
        if not self.has_writeback:
            return False
        for row_num, title in tasks:
            await self.push_task_done(
                row_number=row_num, task_date=task_date, title=title, done=done
            )
        return True

    async def push_add_tasks(self, *, task_date: date, items) -> list[int] | None:
        if not self.has_writeback:
            return None
        item_list = list(items)
        self.added_log.append((task_date, item_list))
        next_row = max((t.row_number for t in self.tasks), default=1) + 1
        assigned: list[int] = []
        for offset, (title, cat) in enumerate(item_list):
            r = next_row + offset
            self.tasks.append(SheetTask(task_date, r, title, cat, False))
            assigned.append(r)
        return assigned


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
        clear_pending_add(888)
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

        # 1. Tap "🟢 Check Tasks" -> expands task selector in-place
        await on_chore_callback(
            cb,  # type: ignore[arg-type]
            ChoreCb(act="pick", d=d_str, v="h"),
            self.config,
            self.storage,
            type_checked_sheets,  # type: ignore[arg-type]
        )
        picker_labels = [btn.text for row in msg.reply_markup.inline_keyboard for btn in row]
        self.assertTrue(any("Read MBA book" in lbl for lbl in picker_labels))
        self.assertIn("📄 Sheet", picker_labels)

        # 2. Tick task 1 -> updates 🔸 to 🟢, syncs checkbox to Google Sheet, updates progress to 50% COMPLETED (1/2)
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
        self.assertIn(f"1. {ICON_DONE} Read MBA book — 10 pages", msg.text)
        self.assertTrue(self.sheets.tasks[0].sheet_done)
        self.assertEqual(len(self.sheets.toggled_log), 1)

        # 3. Tap "🔄 Refresh" after adding a 3rd task in Google Sheet -> preserves task 1 completion!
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
        self.assertIn(f"1. {ICON_DONE} Read MBA book — 10 pages", msg.text)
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

    async def test_add_chore_flow_direct_command_and_offline_to_online_sheet_connect(self) -> None:
        # Start with write-back initially unlinked (simulating fresh setup before /connect)
        offline_sheets = _FakeSheets(
            [SheetTask(self.today, 2, "Morning reading", "Learning", False)],
            writeback=False,
        )

        # 1. User taps "➕ Add Chore" button -> receives short prompt
        prompt_msg = _FakeMessage(chat_id=888, text=BTN_ADD)
        await cmd_add(prompt_msg, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("Add Chore", prompt_msg.answered[-1]["text"])

        # 2. User types two chores on separate lines (with bullet & hashtag category)
        input_msg = _FakeMessage(
            chat_id=888,
            text="- Gym workout 40m #Health\n- Prepare microeconomics slides | Study",
        )
        await on_pending_add_chore_text(
            input_msg, self.config, self.storage, offline_sheets  # type: ignore[arg-type]
        )
        self.assertIn(f"{ICON_DONE} <b>Added 2 chores", input_msg.answered[-1]["text"])

        # Syncing CSV while write-back is still offline MUST preserve local Telegram chores!
        await sync_user_day(offline_sheets, self.storage, 888, self.today, force=True)
        day_tasks = self.storage.get_day_tasks(888, self.today)
        self.assertEqual(len(day_tasks), 3)
        self.assertEqual(day_tasks[1].title, "Gym workout 40m")
        self.assertEqual(day_tasks[1].category, "Health")
        self.assertEqual(day_tasks[2].category, "Study")

        # Tick one local chore and one sheet chore before connecting write-back
        self.storage.toggle_task(888, day_tasks[0].id)
        self.storage.toggle_task(888, day_tasks[1].id)

        # 3. User pastes deployed Apps Script Web App URL directly into Telegram chat!
        url_msg = _FakeMessage(
            chat_id=888,
            text="https://script.google.com/macros/s/AKfycbxTestWebhookUrl12345/exec",
        )
        await on_apps_script_url_pasted(url_msg, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("2-Way Google Sheet Sync Active!", url_msg.answered[-1]["text"])
        self.assertTrue(offline_sheets.has_writeback)

        # Pending local chores AND ticks were automatically flushed into Google Sheets!
        sheet_titles = [t.title for t in offline_sheets.tasks]
        self.assertIn("Gym workout 40m", sheet_titles)
        self.assertIn("Prepare microeconomics slides", sheet_titles)
        by_title = {t.title: t for t in offline_sheets.tasks}
        self.assertTrue(by_title["Morning reading"].sheet_done)
        self.assertTrue(by_title["Gym workout 40m"].sheet_done)
        self.assertFalse(by_title["Prepare microeconomics slides"].sheet_done)

        # 4. Direct `/add 19.12 Call mentor` adds straight to tomorrow and syncs immediately to Google Sheets
        tomorrow = self.today + timedelta(days=1)
        tom_short = f"{tomorrow.day}.{tomorrow.month:02d}"
        direct_msg = _FakeMessage(chat_id=888, text=f"/add {tom_short} Call mentor")
        await cmd_add(direct_msg, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("Synced to Sheet", direct_msg.answered[-1]["text"])
        tom_sheet_tasks = [t for t in offline_sheets.tasks if t.task_date == tomorrow]
        self.assertEqual(len(tom_sheet_tasks), 1)
        self.assertEqual(tom_sheet_tasks[0].title, "Call mentor")

        # 5. `/connect` without args renders concise setup status
        guide_msg = _FakeMessage(chat_id=888, text="/connect")
        await cmd_connect(guide_msg, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("2-Way Google Sheet Sync", guide_msg.answered[-1]["text"])


if __name__ == "__main__":
    unittest.main()
