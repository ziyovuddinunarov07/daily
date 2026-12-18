"""Interactive settings handlers and schedule configuration."""

from __future__ import annotations

from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.config import Config
from bot.formatter import format_settings, format_sheet_connect_guide
from bot.keyboards import BTN_SETTINGS, SettingsCb, settings_keyboard
from bot.services import sync_user_day
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

router = Router(name="settings")

_WINDOW_PRESETS: list[tuple[int, int]] = [
    (7, 23),   # 07:00 - 23:00 (default: 07:00 AM to 11:00 PM)
    (8, 22),   # 08:00 - 22:00
    (9, 21),   # 09:00 - 21:00
    (0, 23),   # 00:00 - 23:00 (every hour)
]

_CHECKIN_PRESETS: list[tuple[int, int]] = [
    (23, 30),
    (23, 0),
    (22, 30),
    (23, 45),
    (22, 0),
]

_EMPTY_MODES = ["once", "hourly", "off"]


def _next_preset(current: tuple[int, int], presets: list[tuple[int, int]]) -> tuple[int, int]:
    if current in presets:
        idx = (presets.index(current) + 1) % len(presets)
        return presets[idx]
    return presets[0]


@router.message(Command("settings"))
@router.message(F.text == BTN_SETTINGS)
async def cmd_settings(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient | None = None,
) -> None:
    user = storage.get_user(message.chat.id)
    if user is None:
        return
    now = datetime.now(config.tz)
    two_way_on = bool(
        (sheets is not None and getattr(sheets, "has_writeback", False))
        or config.has_two_way_config
    )
    text = format_settings(
        user,
        tz_name=config.timezone_name,
        now=now,
        two_way_enabled=two_way_on,
    )
    markup = settings_keyboard(
        user,
        now=now,
        sheet_url=config.sheet_edit_url,
        two_way_enabled=two_way_on,
    )
    await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


@router.callback_query(SettingsCb.filter())
async def on_settings_callback(
    callback: CallbackQuery,
    callback_data: SettingsCb,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    if not callback.message:
        await callback.answer()
        return

    chat_id = callback.message.chat.id
    user = storage.get_user(chat_id)
    if user is None:
        await callback.answer("Please send /start first.")
        return

    now = datetime.now(config.tz)
    act = callback_data.act
    toast = ""

    if act == "link":
        two_way_on = bool(getattr(sheets, "has_writeback", False) or config.has_two_way_config)
        sa_email = getattr(sheets, "service_account_email", None)
        await callback.message.answer(
            format_sheet_connect_guide(
                config.sheet_edit_url,
                is_connected=two_way_on,
                service_account_email=sa_email,
            ),
            disable_web_page_preview=True,
        )
        await callback.answer()
        return

    if act == "hr":
        user = storage.update_user_settings(chat_id, hourly_enabled=not user.hourly_enabled)
        toast = f"Hourly reminders {'enabled' if user.hourly_enabled else 'paused'}"
    elif act == "win":
        nxt_start, nxt_end = _next_preset(
            (user.active_start_hour, user.active_end_hour), _WINDOW_PRESETS
        )
        user = storage.update_user_settings(
            chat_id, active_start_hour=nxt_start, active_end_hour=nxt_end
        )
        toast = f"Active window: {nxt_start:02d}:00–{nxt_end:02d}:00"
    elif act == "chk":
        nxt_h, nxt_m = _next_preset((user.checkin_hour, user.checkin_minute), _CHECKIN_PRESETS)
        user = storage.update_user_settings(chat_id, checkin_hour=nxt_h, checkin_minute=nxt_m)
        toast = f"Check-in set to {nxt_h:02d}:{nxt_m:02d}"
    elif act == "emp":
        idx = (_EMPTY_MODES.index(user.empty_day_mode) + 1) % len(_EMPTY_MODES) if user.empty_day_mode in _EMPTY_MODES else 0
        nxt_mode = _EMPTY_MODES[idx]
        user = storage.update_user_settings(chat_id, empty_day_mode=nxt_mode)
        toast = f"Empty-day alerts: {nxt_mode}"
    elif act == "done":
        user = storage.update_user_settings(
            chat_id, notify_when_all_done=not user.notify_when_all_done
        )
        toast = (
            "Will congratulate even at 100%"
            if user.notify_when_all_done
            else "Quiet once 100% completed"
        )
    elif act == "snz2":
        until = now + timedelta(hours=2)
        user = storage.update_user_settings(chat_id, snoozed_until=until)
        toast = f"Snoozed until {until.strftime('%H:%M')}"
    elif act == "unsnz":
        user = storage.update_user_settings(chat_id, snoozed_until=None)
        toast = "Alerts resumed!"
    elif act == "sync":
        sync_res = await sync_user_day(sheets, storage, chat_id, now.date(), force=True)
        toast = (
            "⚠️ Google Sheet unreachable (using cache)"
            if sync_res.from_cache
            else f"🔄 Synced ({len(sync_res.tasks)} tasks today)"
        )

    two_way_on = bool(getattr(sheets, "has_writeback", False) or config.has_two_way_config)
    text = format_settings(
        user,
        tz_name=config.timezone_name,
        now=now,
        two_way_enabled=two_way_on,
    )
    markup = settings_keyboard(
        user,
        now=now,
        sheet_url=config.sheet_edit_url,
        two_way_enabled=two_way_on,
    )
    try:
        await callback.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise

    await callback.answer(toast)
