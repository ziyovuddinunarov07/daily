"""Common commands (/start, /help, /sync, /connect) and access/registration middleware."""

from __future__ import annotations

import html
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.config import (
    APPS_SCRIPT_URL_PREFIX,
    APPS_SCRIPT_URL_SUFFIX,
    Config,
    clean_apps_script_url,
    is_apps_script_url,
    is_google_spreadsheet_url,
    is_render_environment,
)
from bot.formatter import ICON_DONE, format_help, format_sheet_connect_guide, format_welcome
from bot.handlers.chores import clear_pending_add, has_pending_add_session
from bot.keyboards import (
    BTN_CHECKIN,
    BTN_SETTINGS,
    BTN_STATS,
    BTN_TODAY,
    main_reply_keyboard,
    welcome_inline_keyboard,
)
from bot.models import DaySummary
from bot.services import connect_writeback_url, sync_user_day, sync_user_recent_history
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)
router = Router(name="common")

_NON_ADD_MENU_BUTTONS = frozenset({BTN_TODAY, BTN_CHECKIN, BTN_STATS, BTN_SETTINGS})


class AccessAndUserMiddleware(BaseMiddleware):
    """Enforce optional ALLOWED_CHAT_IDS and keep active users registered in SQLite."""

    def __init__(self, config: Config, storage: Storage) -> None:
        self.config = config
        self.storage = storage

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        chat_id: int | None = None
        username = ""
        first_name = ""

        if isinstance(event, Message):
            chat_id = event.chat.id
            if event.from_user:
                username = event.from_user.username or ""
                first_name = event.from_user.first_name or ""
            raw_text = (event.text or "").strip()
            if raw_text in _NON_ADD_MENU_BUTTONS or (
                raw_text.startswith("/") and not raw_text.lower().startswith(("/add", "/cancel"))
            ):
                clear_pending_add(chat_id)
        elif isinstance(event, CallbackQuery):
            if event.message:
                chat_id = event.message.chat.id
            elif event.from_user:
                chat_id = event.from_user.id
            if event.from_user:
                username = event.from_user.username or ""
                first_name = event.from_user.first_name or ""

        if chat_id is not None:
            if self.config.allowed_chat_ids and chat_id not in self.config.allowed_chat_ids:
                if isinstance(event, CallbackQuery):
                    await event.answer("⛔ Unauthorized.", show_alert=True)
                elif isinstance(event, Message):
                    await event.answer(
                        "⛔ This bot is private. Access is restricted to authorized users."
                    )
                return None

            user_settings = self.storage.upsert_user(
                chat_id,
                username=username,
                first_name=first_name,
                default_checkin_hour=self.config.checkin_hour,
                default_checkin_minute=self.config.checkin_minute,
                default_start_hour=self.config.reminder_start_hour,
                default_end_hour=self.config.reminder_end_hour,
            )
            data["user_settings"] = user_settings

        return await handler(event, data)


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    now = datetime.now(config.tz)
    today = now.date()

    await sync_user_recent_history(sheets, storage, message.chat.id, today, days=31, force=True)
    sync_res = await sync_user_day(sheets, storage, message.chat.id, today, force=False)

    summary = DaySummary(
        task_date=today,
        total=len(sync_res.tasks),
        completed=sum(1 for t in sync_res.tasks if t.done),
        pending=sum(1 for t in sync_res.tasks if not t.done),
        tasks=sync_res.tasks,
    )
    user = storage.get_user(message.chat.id)
    checkin_str = (
        f"{user.checkin_hour:02d}:{user.checkin_minute:02d}"
        if user
        else f"{config.checkin_hour:02d}:{config.checkin_minute:02d}"
    )
    two_way_on = bool(getattr(sheets, "has_writeback", False) or config.has_two_way_config)

    text = format_welcome(
        first_name=message.from_user.first_name if message.from_user else "",
        summary=summary,
        tz_name=config.timezone_name,
        checkin_time=checkin_str,
        chat_id=message.chat.id,
        from_cache=sync_res.from_cache,
        two_way_enabled=two_way_on,
    )
    await message.answer(
        f"{ICON_DONE} <b>Daily Chores Ready</b>",
        reply_markup=main_reply_keyboard(),
    )
    await message.answer(
        text,
        reply_markup=welcome_inline_keyboard(today, config.sheet_edit_url),
        disable_web_page_preview=True,
    )


@router.message(Command("help"))
async def cmd_help(message: Message, config: Config, storage: Storage) -> None:
    user = storage.get_user(message.chat.id)
    checkin_str = (
        f"{user.checkin_hour:02d}:{user.checkin_minute:02d}"
        if user
        else f"{config.checkin_hour:02d}:{config.checkin_minute:02d}"
    )
    await message.answer(
        format_help(checkin_str, config.timezone_name),
        reply_markup=main_reply_keyboard(),
    )


@router.message(Command("sync"))
async def cmd_sync(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    today = datetime.now(config.tz).date()
    ok, err = await sync_user_recent_history(
        sheets, storage, message.chat.id, today, days=31, force=True, authoritative=True
    )
    summary = storage.get_day_summary(message.chat.id, today)
    if ok:
        await message.answer(
            f"🔄 <b>Google Sheet synced!</b>\n"
            f"Today (<code>{today.day}.{today.month:02d}</code>): "
            f"<b>{summary.completed}/{summary.total}</b> completed."
        )
    else:
        await message.answer(
            f"⚠️ <b>Google Sheet unreachable.</b>\n"
            f"Showing cached tasks ({summary.completed}/{summary.total} today).\n"
            f"<i>{html.escape(str(err))}</i>"
        )


def _format_spreadsheet_url_mistake_message() -> str:
    return (
        "❌ <b>That is a Google Spreadsheet link, not an Apps Script Web App URL.</b>\n\n"
        "• <code>GOOGLE_SHEET_URL</code> takes the spreadsheet link "
        "(<code>https://docs.google.com/spreadsheets/d/.../edit</code>).\n"
        "• <code>GOOGLE_APPS_SCRIPT_URL</code> (and <code>/connect</code>) requires the deployed "
        "Apps Script Web App URL:\n"
        "<code>https://script.google.com/macros/s/.../exec</code>"
    )


async def _apply_connect_url(
    message: Message,
    *,
    raw_url: str,
    secret: str | None,
    sheets: GoogleSheetClient,
    storage: Storage,
    config: Config | None = None,
) -> None:
    cleaned_url = clean_apps_script_url(raw_url) or raw_url.strip()
    if is_google_spreadsheet_url(cleaned_url):
        await message.answer(
            _format_spreadsheet_url_mistake_message(),
            disable_web_page_preview=True,
        )
        return
    if not is_apps_script_url(cleaned_url):
        await message.answer(
            "❌ <b>Invalid Apps Script Web App URL.</b>\n\n"
            f"<code>GOOGLE_APPS_SCRIPT_URL</code> must start with "
            f"<code>{APPS_SCRIPT_URL_PREFIX}</code> and end with <code>{APPS_SCRIPT_URL_SUFFIX}</code>.\n"
            "Example: <code>https://script.google.com/macros/s/.../exec</code>",
            disable_web_page_preview=True,
        )
        return

    ok, info, flushed = await connect_writeback_url(
        sheets, storage, message.chat.id, cleaned_url, secret=secret
    )
    if not ok:
        await message.answer(
            f"⚠️ <b>Could not connect to Apps Script Web App:</b>\n"
            f"<i>{html.escape(info)}</i>",
            disable_web_page_preview=True,
        )
        return

    flush_line = f"\n🔄 Synced <b>{flushed}</b> pending update(s) to Sheet." if flushed else ""
    render_line = ""
    if is_render_environment():
        is_render_synced = (
            storage.get_app_setting("apps_script_render_env_synced") == cleaned_url
            or (config is not None and config.apps_script_url == cleaned_url)
        )
        if is_render_synced:
            render_line = (
                "\n☁️ Saved permanently in Render Environment "
                "(<code>GOOGLE_APPS_SCRIPT_URL</code>)."
            )
        else:
            render_line = (
                "\n\n📌 <b>Keep saved across Render restarts:</b>\n"
                "In Render Dashboard → <b>Environment</b>, set:\n"
                f"<code>GOOGLE_APPS_SCRIPT_URL={html.escape(cleaned_url)}</code>"
            )

    await message.answer(
        f"{ICON_DONE} <b>2-Way Google Sheet Sync Active!</b>\n"
        f"📄 <b>{html.escape(info)}</b>{flush_line}\n"
        f"Ticks and new chores from Telegram now update your Google Sheet automatically."
        f"{render_line}",
        disable_web_page_preview=True,
    )


@router.message(Command("connect"))
async def cmd_connect(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        two_way_on = bool(getattr(sheets, "has_writeback", False) or config.has_two_way_config)
        sa_email = getattr(sheets, "service_account_email", None)
        await message.answer(
            format_sheet_connect_guide(
                config.sheet_edit_url,
                is_connected=two_way_on,
                service_account_email=sa_email,
            ),
            disable_web_page_preview=True,
        )
        return

    raw_url = parts[1].strip()
    secret = parts[2].strip() if len(parts) >= 3 else None
    await _apply_connect_url(
        message,
        raw_url=raw_url,
        secret=secret,
        sheets=sheets,
        storage=storage,
        config=config,
    )


@router.message(lambda m: bool(m.text) and is_apps_script_url(m.text))
async def on_apps_script_url_pasted(
    message: Message,
    storage: Storage,
    sheets: GoogleSheetClient,
    config: Config | None = None,
) -> None:
    """Allow pasting the deployed Google Apps Script Web App URL directly into chat."""
    clear_pending_add(message.chat.id)
    await _apply_connect_url(
        message,
        raw_url=(message.text or "").strip(),
        secret=None,
        sheets=sheets,
        storage=storage,
        config=config,
    )


@router.message(
    lambda m: bool(m.text)
    and not m.text.strip().startswith("/")
    and not has_pending_add_session(m.chat.id)
    and is_google_spreadsheet_url(m.text)
)
async def on_spreadsheet_url_pasted(message: Message) -> None:
    """Guide the user if they paste a docs.google.com/spreadsheets/... URL instead of an Apps Script /exec URL."""
    await message.answer(
        _format_spreadsheet_url_mistake_message(),
        disable_web_page_preview=True,
    )
