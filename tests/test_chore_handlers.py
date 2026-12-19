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
from bot.handlers import setup_routers
from bot.handlers.common import (
    cmd_connect,
    cmd_help,
    cmd_start,
    on_apps_script_url_pasted,
    on_spreadsheet_url_pasted,
)
from bot.main import register_bot_commands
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

    async def answer(self, text: str, reply_markup=None, disable_web_page_preview: bool = True) -> "_FakeMessage":
        child = _FakeMessage(chat_id=self.chat.id, text=text)
        child.reply_markup = reply_markup
        self.text = text
        self.reply_markup = reply_markup
        self.answered.append({"text": text, "reply_markup": reply_markup, "message": child})
        return child

    async def edit_text(self, text: str, reply_markup=None, disable_web_page_preview: bool = True) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.edited.append({"text": text, "reply_markup": reply_markup})


class _FakeCallback:
    def __init__(self, message: _FakeMessage) -> None:
        self.message = message
        self.from_user = message.from_user
        self.toasts: list[str | None] = []
        self.alerts: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.toasts.append(text)
        self.alerts.append((text, show_alert))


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

    async def test_calendar_date_picker_flow_sheet_autowrite_error_alerts_and_drift_healing(self) -> None:
        # 1. Start viewing today's checklist (/today)
        today_msg = _FakeMessage(chat_id=888, text="/today")
        await cmd_today(today_msg, self.config, self.storage, self.sheets)  # type: ignore[arg-type]
        self.assertIn("Read MBA book", today_msg.answered[-1]["text"])

        # 2. Tap "➕ Add Chore" -> displays calendar grid from today through end of month + "Select a day to add a chore:"
        prompt_msg = _FakeMessage(chat_id=888, text=BTN_ADD)
        await cmd_add(prompt_msg, self.config, self.storage, self.sheets)  # type: ignore[arg-type]
        picker_reply = prompt_msg.answered[-1]
        self.assertIn("Select a day to add a chore:", picker_reply["text"])
        picker_buttons = [
            btn.text for row in picker_reply["reply_markup"].inline_keyboard for btn in row
        ]
        today_ddmm = f"{self.today.day:02d}.{self.today.month:02d}"
        self.assertIn(f"{ICON_DONE} {today_ddmm}", picker_buttons)
        self.assertIn("❌ Cancel", picker_buttons)

        # 3. Pick a date (today) from the calendar grid -> transitions to "+ Add Chore — DD.MM" with Change Date & Cancel
        picker_card: _FakeMessage = picker_reply["message"]
        picker_cb = _FakeCallback(picker_card)
        today_compact = self.today.strftime("%Y%m%d")
        await on_chore_callback(
            picker_cb,  # type: ignore[arg-type]
            ChoreCb(act="add_d", d=today_compact, v="t"),
            self.config,
            self.storage,
            self.sheets,  # type: ignore[arg-type]
        )
        self.assertIn(f"Add Chore — {today_ddmm}", picker_card.text)
        self.assertIn("Type chore below", picker_card.text)
        input_buttons = [
            btn.text for row in picker_card.reply_markup.inline_keyboard for btn in row
        ]
        self.assertEqual(input_buttons, ["◀ Change Date", "❌ Cancel"])

        # 4. Tap "◀ Change Date" -> returns to calendar grid with selected date highlighted as ✅ DD.MM
        await on_chore_callback(
            picker_cb,  # type: ignore[arg-type]
            ChoreCb(act="add_cal", d=today_compact, v="t"),
            self.config,
            self.storage,
            self.sheets,  # type: ignore[arg-type]
        )
        reopened_labels = [
            btn.text for row in picker_card.reply_markup.inline_keyboard for btn in row
        ]
        self.assertIn(f"✅ {today_ddmm}", reopened_labels)

        # Re-select today and submit multi-line chores (including blank whitespace lines to ignore)
        await on_chore_callback(
            picker_cb,  # type: ignore[arg-type]
            ChoreCb(act="add_d", d=today_compact, v="t"),
            self.config,
            self.storage,
            self.sheets,  # type: ignore[arg-type]
        )
        input_msg = _FakeMessage(
            chat_id=888,
            text="\n   \n- Gym workout 40m\n  \nPrepare microeconomics slides\n",
        )
        await on_pending_add_chore_text(
            input_msg, self.config, self.storage, self.sheets  # type: ignore[arg-type]
        )
        reply_html = input_msg.answered[-1]["text"]
        self.assertIn(f"Added 2 chore(s) to {today_ddmm} in Google Sheet.", reply_html)
        # Because added date matches currently viewed date (today), refreshed chore list is shown
        self.assertIn("Gym workout 40m", reply_html)
        self.assertIn("Prepare microeconomics slides", reply_html)

        # 5. Add chore for a DIFFERENT date (tomorrow or next month) while viewing today -> confirms without hijacking today's view
        other_date = self.today + timedelta(days=1)
        other_ddmm = f"{other_date.day:02d}.{other_date.month:02d}"
        direct_msg = _FakeMessage(chat_id=888, text=f"/add {other_ddmm} Call mentor")
        await cmd_add(direct_msg, self.config, self.storage, self.sheets)  # type: ignore[arg-type]
        other_reply = direct_msg.answered[-1]["text"]
        self.assertIn(f"Added 1 chore(s) to {other_ddmm} in Google Sheet.", other_reply)
        self.assertNotIn("📋", other_reply)

        # 6. Cancel button cleanly clears pending add-chore state
        cancel_prompt = _FakeMessage(chat_id=888, text=BTN_ADD)
        await cmd_add(cancel_prompt, self.config, self.storage, self.sheets)  # type: ignore[arg-type]
        cancel_card: _FakeMessage = cancel_prompt.answered[-1]["message"]
        cancel_cb = _FakeCallback(cancel_card)
        await on_chore_callback(
            cancel_cb,  # type: ignore[arg-type]
            ChoreCb(act="add_x", d=today_compact, v="t"),
            self.config,
            self.storage,
            self.sheets,  # type: ignore[arg-type]
        )
        self.assertIn("Cancelled", cancel_card.text)

        # 7. On write error (e.g. write-back offline or API error), do NOT silently flip icon in Telegram; show_alert=True!
        broken_sheets = _FakeSheets(list(self.sheets.tasks), writeback=False)
        day_tasks = self.storage.get_day_tasks(888, self.today)
        unchecked_task = next(t for t in day_tasks if not t.done)
        checklist_card = _FakeMessage(chat_id=888, text="Checklist before failed tap")
        fail_cb = _FakeCallback(checklist_card)
        await on_chore_callback(
            fail_cb,  # type: ignore[arg-type]
            ChoreCb(act="tog", tid=unchecked_task.id, d=today_compact, v="t"),
            self.config,
            self.storage,
            broken_sheets,  # type: ignore[arg-type]
        )
        # Message must NOT be edited/flipped, task remains False in DB, and show_alert=True was triggered
        self.assertEqual(len(checklist_card.edited), 0)
        still_unchecked = self.storage.get_task(888, unchecked_task.id)
        assert still_unchecked is not None
        self.assertFalse(still_unchecked.done)
        alert_text, alert_flag = fail_cb.alerts[-1]
        self.assertTrue(alert_flag)
        self.assertIn("Sync failed", alert_text or "")

        # 8. Stale drift healing (row 176 'get book from universiy' green in DB while FALSE in Google Sheet)
        self.sheets.tasks.append(
            SheetTask(self.today, 176, "get book from universiy", "", False)
        )
        await sync_user_day(self.sheets, self.storage, 888, self.today, force=True)
        row176_task = next(
            t for t in self.storage.get_day_tasks(888, self.today) if t.sheet_row == 176
        )
        # Artificially corrupt local SQLite state to done=True while sheet_done=False (legacy bug)
        self.storage.toggle_task(888, row176_task.id)
        self.assertTrue(self.storage.get_task(888, row176_task.id).done)  # type: ignore[union-attr]
        # Pressing 🔄 Sync heals the drift back to False matching Google Sheet Column C!
        sync_card = _FakeMessage(chat_id=888, text="Before sync")
        sync_cb = _FakeCallback(sync_card)
        await on_chore_callback(
            sync_cb,  # type: ignore[arg-type]
            ChoreCb(act="sync", d=today_compact, v="t"),
            self.config,
            self.storage,
            self.sheets,  # type: ignore[arg-type]
        )
        healed = self.storage.get_task(888, row176_task.id)
        assert healed is not None
        self.assertFalse(healed.done)
        self.assertFalse(healed.sheet_done)

        # 9. /connect rejects spreadsheet URLs and non-/exec URLs with clear instructions, and connects valid /exec URLs
        offline_sheets = _FakeSheets([], writeback=False)
        bad_sheet_connect = _FakeMessage(
            chat_id=888,
            text=f"/connect {self.doc_url}",
        )
        await cmd_connect(bad_sheet_connect, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        bad_sheet_reply = bad_sheet_connect.answered[-1]["text"]
        self.assertIn("GOOGLE_SHEET_URL", bad_sheet_reply)
        self.assertIn("GOOGLE_APPS_SCRIPT_URL", bad_sheet_reply)
        self.assertIn("https://script.google.com/macros/s/.../exec", bad_sheet_reply)
        self.assertFalse(offline_sheets.has_writeback)

        bad_dev_connect = _FakeMessage(
            chat_id=888,
            text="/connect https://script.google.com/macros/s/AKfycbxTestWebhookUrl12345/dev",
        )
        await cmd_connect(bad_dev_connect, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("https://script.google.com/macros/s/", bad_dev_connect.answered[-1]["text"])
        self.assertIn("/exec", bad_dev_connect.answered[-1]["text"])
        self.assertFalse(offline_sheets.has_writeback)

        pasted_sheet_msg = _FakeMessage(chat_id=888, text=self.doc_url)
        await on_spreadsheet_url_pasted(pasted_sheet_msg)  # type: ignore[arg-type]
        self.assertIn("GOOGLE_SHEET_URL", pasted_sheet_msg.answered[-1]["text"])
        self.assertIn("GOOGLE_APPS_SCRIPT_URL", pasted_sheet_msg.answered[-1]["text"])

        url_msg = _FakeMessage(
            chat_id=888,
            text="https://script.google.com/macros/s/AKfycbxTestWebhookUrl12345/exec",
        )
        await on_apps_script_url_pasted(url_msg, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("2-Way Google Sheet Sync Active!", url_msg.answered[-1]["text"])
        guide_msg = _FakeMessage(chat_id=888, text="/connect")
        await cmd_connect(guide_msg, self.config, self.storage, offline_sheets)  # type: ignore[arg-type]
        self.assertIn("2-Way Google Sheet Sync", guide_msg.answered[-1]["text"])

        # 10. News router and /news bot command are completely removed
        root_router = setup_routers()
        sub_router_names = [r.name for r in root_router.sub_routers]
        self.assertEqual(sub_router_names, ["common", "chores", "settings"])

        captured_cmds = []

        class _CmdBot:
            async def set_my_commands(self, cmds) -> None:
                captured_cmds.extend(cmds)

        await register_bot_commands(_CmdBot())  # type: ignore[arg-type]
        self.assertNotIn("news", [c.command for c in captured_cmds])

    async def test_render_environment_apps_script_persistence_and_restart_survival(self) -> None:
        import json
        import os
        import httpx
        from bot.config import load_config
        from bot.services import connect_writeback_url
        from bot.sheets import GoogleSheetClient

        webhook_url = "https://script.google.com/macros/s/AKfycbxRenderPersistent999/exec"
        old_env = {
            k: os.environ.pop(k, None)
            for k in (
                "RENDER",
                "RENDER_SERVICE_ID",
                "RENDER_API_KEY",
                "GOOGLE_APPS_SCRIPT_URL",
                "GOOGLE_APPS_SCRIPT_SECRET",
            )
        }
        try:
            # Case A: Running on Render without RENDER_API_KEY -> /connect activates sync and prints Render env var reminder
            os.environ["RENDER"] = "true"
            os.environ["RENDER_SERVICE_ID"] = "srv-dailychores123"
            offline_sheets = _FakeSheets([], writeback=False)
            connect_msg = _FakeMessage(chat_id=888, text=f"/connect {webhook_url}")
            await cmd_connect(
                connect_msg, self.config, self.storage, offline_sheets  # type: ignore[arg-type]
            )
            reply_a = connect_msg.answered[-1]["text"]
            self.assertIn("2-Way Google Sheet Sync Active!", reply_a)
            self.assertIn(f"GOOGLE_APPS_SCRIPT_URL={webhook_url}", reply_a)

            # Case B: Running on Render WITH RENDER_API_KEY -> auto-saves GOOGLE_APPS_SCRIPT_URL via Render REST API PUT
            os.environ["RENDER_API_KEY"] = "rnd_test_api_key_abc"
            render_put_calls: list[tuple[str, str, dict]] = []

            def render_api_handler(req: httpx.Request) -> httpx.Response:
                body = json.loads(req.content.decode("utf-8"))
                render_put_calls.append(
                    (req.method, str(req.url), {"auth": req.headers.get("Authorization"), "body": body})
                )
                return httpx.Response(200, json={"key": "GOOGLE_APPS_SCRIPT_URL", "value": body["value"]})

            mock_render_http = httpx.AsyncClient(transport=httpx.MockTransport(render_api_handler))
            try:
                ok, _, _ = await connect_writeback_url(
                    offline_sheets,  # type: ignore[arg-type]
                    self.storage,
                    888,
                    webhook_url,
                    render_http_client=mock_render_http,
                )
                self.assertTrue(ok)
                self.assertEqual(len(render_put_calls), 1)
                method, called_url, meta = render_put_calls[0]
                self.assertEqual(method, "PUT")
                self.assertEqual(
                    called_url,
                    "https://api.render.com/v1/services/srv-dailychores123/env-vars/GOOGLE_APPS_SCRIPT_URL",
                )
                self.assertEqual(meta["auth"], "Bearer rnd_test_api_key_abc")
                self.assertEqual(meta["body"], {"value": webhook_url})
                self.assertEqual(
                    self.storage.get_app_setting("apps_script_render_env_synced"),
                    webhook_url,
                )

                # Subsequent /connect message confirms permanent Render Environment storage
                confirm_msg = _FakeMessage(chat_id=888, text=f"/connect {webhook_url}")
                await cmd_connect(
                    confirm_msg, self.config, self.storage, offline_sheets  # type: ignore[arg-type]
                )
                self.assertIn("Saved permanently in Render Environment", confirm_msg.answered[-1]["text"])
            finally:
                await mock_render_http.aclose()

            # Case C: Simulate Render container restart with ephemeral SQLite wiped, reloading solely from GOOGLE_APPS_SCRIPT_URL env var
            env_file = Path(self._tmp.name) / "render_restart.env"
            env_file.write_text(
                f"TELEGRAM_BOT_TOKEN=123:test\nGOOGLE_SHEET_URL={self.doc_url}\n",
                encoding="utf-8",
            )
            os.environ["GOOGLE_APPS_SCRIPT_URL"] = webhook_url
            restarted_cfg = load_config(env_file)
            fresh_db = Storage(Path(self._tmp.name) / "ephemeral_wiped.sqlite3", self.tz)
            try:
                saved_url = restarted_cfg.apps_script_url or fresh_db.get_app_setting("apps_script_url")
                restarted_client = GoogleSheetClient(
                    csv_export_url=restarted_cfg.csv_export_url,
                    apps_script_url=saved_url,
                    sheet_id=restarted_cfg.sheet_id,
                    sheet_gid=restarted_cfg.sheet_gid,
                )
                try:
                    self.assertTrue(restarted_client.has_writeback)
                    self.assertEqual(restarted_client.apps_script_url, webhook_url)
                finally:
                    await restarted_client.close()
            finally:
                fresh_db.close()
        finally:
            for k, v in old_env.items():
                if v is not None:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
