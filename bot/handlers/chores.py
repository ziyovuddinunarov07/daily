"""Handlers for viewing chores, adding chores, ticking tasks, daily check-in, and analytics."""

from __future__ import annotations

import html
import logging
from datetime import date, datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.config import Config, is_apps_script_url
from bot.formatter import (
    ICON_DONE,
    ICON_PENDING,
    extract_hourly_push_sentence,
    format_add_chore_prompt,
    format_checklist,
    format_date_short,
    format_hourly_briefing,
    format_stats,
    pick_hourly_push_sentence,
)
from bot.keyboards import (
    BTN_ADD,
    BTN_CHECKIN,
    BTN_NEWS,
    BTN_SETTINGS,
    BTN_STATS,
    BTN_TODAY,
    ChoreCb,
    NotifyCb,
    add_chore_keyboard,
    checklist_keyboard,
    hourly_briefing_keyboard,
    parse_compact_date,
)
from bot.models import DaySummary
from bot.services import (
    add_chores_and_sync_back,
    parse_chore_input_lines,
    set_all_done_and_sync_back,
    sync_user_day,
    sync_user_recent_history,
    toggle_task_and_sync_back,
)
from bot.sheets import GoogleSheetClient, parse_sheet_date
from bot.storage import Storage

logger = logging.getLogger(__name__)
router = Router(name="chores")

_MENU_BUTTON_TEXTS = frozenset(
    {BTN_TODAY, BTN_ADD, BTN_CHECKIN, BTN_NEWS, BTN_STATS, BTN_SETTINGS}
)
_pending_add_dates: dict[int, date] = {}


def clear_pending_add(chat_id: int) -> None:
    """Cancel any in-progress Add Chore prompt for chat_id."""
    _pending_add_dates.pop(chat_id, None)


def set_pending_add(chat_id: int, target_date: date) -> None:
    """Put chat_id into 1-step Add Chore input mode for target_date."""
    _pending_add_dates[chat_id] = target_date


def get_pending_add(chat_id: int) -> date | None:
    """Return active target_date if chat_id is currently adding a chore."""
    return _pending_add_dates.get(chat_id)


async def _safe_edit_message(
    message: Message,
    text: str,
    *,
    reply_markup: object,
) -> bool:
    try:
        await message.edit_text(
            text=text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return False
        raise


def _build_summary(task_date: date, tasks: list) -> DaySummary:
    completed = sum(1 for t in tasks if t.done)
    total = len(tasks)
    return DaySummary(
        task_date=task_date,
        total=total,
        completed=completed,
        pending=total - completed,
        tasks=tasks,
    )


async def _send_day_view(
    message: Message,
    *,
    chat_id: int,
    target_date: date,
    is_checkin: bool,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    sync_res = await sync_user_day(sheets, storage, chat_id, target_date, force=True)
    summary = _build_summary(target_date, sync_res.tasks)
    view = "c" if is_checkin else "t"
    text = format_checklist(
        summary,
        is_checkin=is_checkin,
        confirmed=False,
        from_cache=sync_res.from_cache,
    )
    markup = checklist_keyboard(
        summary,
        view=view,
        sheet_url=config.sheet_edit_url,
        confirmed=False,
    )
    await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


async def _handle_added_chores_reply(
    message: Message,
    *,
    chat_id: int,
    target_date: date,
    raw_input: str,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    items = parse_chore_input_lines(raw_input)
    if not items:
        await message.answer("🔸 Please type at least one chore title.")
        return

    # Sync existing rows for that day first so row indices are current
    await sync_user_day(sheets, storage, chat_id, target_date, force=False)
    created, synced_to_sheet = await add_chores_and_sync_back(
        sheets, storage, chat_id, target_date, items
    )
    summary = storage.get_day_summary(chat_id, target_date)

    count = len(created)
    noun = "chore" if count == 1 else "chores"
    sheet_note = " • Synced to Sheet" if synced_to_sheet else ""
    banner = f"{ICON_DONE} <b>Added {count} {noun} ({format_date_short(target_date)}){sheet_note}</b>"

    checklist_html = format_checklist(summary, is_checkin=False, confirmed=False)
    markup = checklist_keyboard(
        summary,
        view="t",
        sheet_url=config.sheet_edit_url,
        confirmed=False,
    )
    await message.answer(
        f"{banner}\n\n{checklist_html}",
        reply_markup=markup,
        disable_web_page_preview=True,
    )


@router.message(Command("today"))
@router.message(F.text == BTN_TODAY)
async def cmd_today(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    today = datetime.now(config.tz).date()
    await _send_day_view(
        message,
        chat_id=message.chat.id,
        target_date=today,
        is_checkin=False,
        config=config,
        storage=storage,
        sheets=sheets,
    )


@router.message(Command("add"))
@router.message(F.text == BTN_ADD)
async def cmd_add(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    today = datetime.now(config.tz).date()
    raw_text = (message.text or "").strip()

    # Check if called as `/add ...` with inline arguments (or multi-line `/add\n...`)
    if raw_text.lower().startswith("/add"):
        remainder = raw_text[4:].strip()
        if remainder.startswith("@"):
            # Strip optional @botusername suffix on `/add@botname ...`
            parts_cmd = remainder.split(maxsplit=1)
            remainder = parts_cmd[1].strip() if len(parts_cmd) > 1 else ""

        if remainder:
            clear_pending_add(message.chat.id)
            target_date = today
            # Support optional leading date token: `/add 19.12 Read MBA book`
            first_line, *other_lines = remainder.splitlines()
            tokens = first_line.strip().split(maxsplit=1)
            if len(tokens) == 2:
                maybe_date = parse_sheet_date(tokens[0], today)
                if maybe_date is not None:
                    target_date = maybe_date
                    remainder = "\n".join([tokens[1], *other_lines])

            await _handle_added_chores_reply(
                message,
                chat_id=message.chat.id,
                target_date=target_date,
                raw_input=remainder,
                config=config,
                storage=storage,
                sheets=sheets,
            )
            return

    set_pending_add(message.chat.id, today)
    await message.answer(
        format_add_chore_prompt(today, today),
        reply_markup=add_chore_keyboard(today, today),
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message) -> None:
    if get_pending_add(message.chat.id) is not None:
        clear_pending_add(message.chat.id)
        await message.answer("✖️ Cancelled.")
    else:
        await message.answer("Nothing to cancel.")


@router.message(Command("checkin"))
@router.message(F.text == BTN_CHECKIN)
async def cmd_checkin(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    today = datetime.now(config.tz).date()
    await _send_day_view(
        message,
        chat_id=message.chat.id,
        target_date=today,
        is_checkin=True,
        config=config,
        storage=storage,
        sheets=sheets,
    )


@router.message(Command("day"))
async def cmd_day(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    today = datetime.now(config.tz).date()
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("📅 Usage: <code>/day 18.12</code>")
        target_date = today
    else:
        parsed = parse_sheet_date(parts[1].strip(), today)
        if parsed is None:
            await message.answer(
                "❌ Invalid date. Example: <code>/day 18.12</code>"
            )
            return
        target_date = parsed

    await _send_day_view(
        message,
        chat_id=message.chat.id,
        target_date=target_date,
        is_checkin=False,
        config=config,
        storage=storage,
        sheets=sheets,
    )


@router.message(Command("stats", "week"))
@router.message(F.text == BTN_STATS)
async def cmd_stats(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    clear_pending_add(message.chat.id)
    today = datetime.now(config.tz).date()
    await sync_user_recent_history(sheets, storage, message.chat.id, today, days=31, force=True)
    summaries = storage.get_period_summaries(message.chat.id, today, days=7)
    streak, total_done, total_tasks = storage.get_streak_and_totals(message.chat.id, today)
    text = format_stats(
        summaries=summaries,
        streak=streak,
        total_done=total_done,
        total_tasks=total_tasks,
    )
    await message.answer(text)


@router.message(
    lambda m: bool(m.text)
    and m.chat.id in _pending_add_dates
    and not m.text.strip().startswith("/")
    and m.text.strip() not in _MENU_BUTTON_TEXTS
    and not is_apps_script_url(m.text)
)
async def on_pending_add_chore_text(
    message: Message,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    target_date = _pending_add_dates.pop(message.chat.id, None) or datetime.now(config.tz).date()
    await _handle_added_chores_reply(
        message,
        chat_id=message.chat.id,
        target_date=target_date,
        raw_input=message.text or "",
        config=config,
        storage=storage,
        sheets=sheets,
    )


@router.callback_query(ChoreCb.filter())
async def on_chore_callback(
    callback: CallbackQuery,
    callback_data: ChoreCb,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    if not callback.message:
        await callback.answer()
        return

    chat_id = callback.message.chat.id
    now = datetime.now(config.tz)
    today = now.date()
    target_date = parse_compact_date(callback_data.d) if callback_data.d else today
    act = callback_data.act
    view = callback_data.v
    from_cache = False
    toast = ""

    if act == "add":
        set_pending_add(chat_id, target_date)
        await callback.message.answer(
            format_add_chore_prompt(target_date, today),
            reply_markup=add_chore_keyboard(target_date, today),
        )
        await callback.answer()
        return

    if act == "add_d":
        set_pending_add(chat_id, target_date)
        await _safe_edit_message(
            callback.message,
            format_add_chore_prompt(target_date, today),
            reply_markup=add_chore_keyboard(target_date, today),
        )
        await callback.answer(f"Date: {format_date_short(target_date)}")
        return

    if act == "add_x":
        clear_pending_add(chat_id)
        try:
            await callback.message.edit_text("✖️ Cancelled.")
        except TelegramBadRequest:
            pass
        await callback.answer("Cancelled")
        return

    if act == "tog":
        updated = await toggle_task_and_sync_back(sheets, storage, chat_id, callback_data.tid)
        if updated is None:
            await callback.answer("Task not found — syncing…", show_alert=False)
            sync_res = await sync_user_day(sheets, storage, chat_id, target_date, force=True)
            from_cache = sync_res.from_cache
        else:
            synced = (
                getattr(sheets, "has_writeback", False)
                and updated.sheet_row > 0
                and updated.sheet_done == updated.done
            )
            suffix = " • Synced to Sheet" if synced else ""
            toast = (
                f"{ICON_DONE} Done{suffix}"
                if updated.done
                else f"{ICON_PENDING} Pending{suffix}"
            )
    elif act == "all":
        await set_all_done_and_sync_back(sheets, storage, chat_id, target_date, done=True)
        toast = f"{ICON_DONE} All tasks completed!"
    elif act == "none":
        await set_all_done_and_sync_back(sheets, storage, chat_id, target_date, done=False)
        toast = f"{ICON_PENDING} All tasks reset"
    elif act in {"sync", "day", "open", "pick"}:
        sync_res = await sync_user_day(
            sheets, storage, chat_id, target_date, force=(act == "sync")
        )
        from_cache = sync_res.from_cache
        if act == "sync":
            toast = "⚠️ Offline cache" if from_cache else "🔄 Synced with Google Sheet!"
        elif act == "pick":
            toast = "Select tasks"
    elif act == "collapse":
        toast = ""
    elif act == "save":
        summary = storage.get_day_summary(chat_id, target_date)
        text = format_checklist(summary, is_checkin=True, confirmed=True)
        markup = checklist_keyboard(
            summary,
            view="c",
            sheet_url=config.sheet_edit_url,
            confirmed=True,
        )
        await _safe_edit_message(callback.message, text, reply_markup=markup)
        await callback.answer("💾 Check-in saved!")
        return
    elif act == "edit":
        view = "c"

    summary = storage.get_day_summary(chat_id, target_date)

    if view in {"h", "hp"}:
        is_picking = (view == "hp" or act == "pick") and act != "collapse" and summary.total > 0
        preserved_sentence = extract_hourly_push_sentence(callback.message.text)
        text = format_hourly_briefing(
            summary,
            now,
            from_cache=from_cache,
            push_sentence=preserved_sentence,
            chat_id=chat_id,
            storage=storage,
        )
        markup = hourly_briefing_keyboard(
            target_date,
            has_tasks=summary.total > 0,
            sheet_url=config.sheet_edit_url,
            summary=summary,
            picking=is_picking,
        )
    else:
        is_checkin = view == "c"
        text = format_checklist(
            summary,
            is_checkin=is_checkin,
            confirmed=False,
            from_cache=from_cache,
        )
        markup = checklist_keyboard(
            summary,
            view="c" if is_checkin else "t",
            sheet_url=config.sheet_edit_url,
            confirmed=False,
        )

    changed = await _safe_edit_message(callback.message, text, reply_markup=markup)
    if not toast and not changed:
        toast = "Up to date"
    await callback.answer(toast or None)


@router.callback_query(NotifyCb.filter())
async def on_notify_callback(
    callback: CallbackQuery,
    callback_data: NotifyCb,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
) -> None:
    if not callback.message:
        await callback.answer()
        return

    chat_id = callback.message.chat.id
    now = datetime.now(config.tz)
    target_date = parse_compact_date(callback_data.d) if callback_data.d else now.date()

    if callback_data.act == "snz2":
        from datetime import timedelta

        user = storage.get_user(chat_id)
        start_h = user.active_start_hour if user else config.reminder_start_hour
        end_h = user.active_end_hour if user else config.reminder_end_hour
        until = now + timedelta(hours=2)
        storage.update_user_settings(chat_id, snoozed_until=until)
        outside_window = (
            start_h <= end_h
            and (
                until.date() > now.date()
                or until.hour > end_h
                or (until.hour == end_h and until.minute > 0)
                or until.hour < start_h
            )
        )
        if outside_window:
            await callback.answer(
                f"🔕 Snoozed — resumes at {start_h:02d}:00"
            )
        else:
            await callback.answer(
                f"🔕 Snoozed until {until.strftime('%H:%M')}"
            )
        return

    if callback_data.act == "mute":
        user = storage.get_user(chat_id)
        chk_h = user.checkin_hour if user else config.checkin_hour
        chk_m = user.checkin_minute if user else config.checkin_minute
        mute_until = now.replace(hour=chk_h, minute=chk_m, second=0, microsecond=0)
        if mute_until <= now:
            from datetime import timedelta

            mute_until = now + timedelta(hours=6)
        storage.update_user_settings(chat_id, snoozed_until=mute_until)
        await callback.answer(
            f"🔕 Muted until {mute_until.strftime('%H:%M')} (check-in still active)."
        )
        return

    if callback_data.act == "test_h":
        sync_res = await sync_user_day(sheets, storage, chat_id, target_date, force=True)
        summary = _build_summary(target_date, sync_res.tasks)
        push_sentence = pick_hourly_push_sentence(
            chat_id=chat_id,
            task_date=target_date,
            storage=storage,
        )
        text = format_hourly_briefing(
            summary,
            now,
            from_cache=sync_res.from_cache,
            push_sentence=push_sentence,
            chat_id=chat_id,
            storage=storage,
        )
        markup = hourly_briefing_keyboard(
            target_date,
            has_tasks=summary.total > 0,
            sheet_url=config.sheet_edit_url,
        )
        await callback.message.answer(text, reply_markup=markup, disable_web_page_preview=True)
        await callback.answer("🔔 Preview sent!")
        return

    if callback_data.act == "test_c":
        await _send_day_view(
            callback.message,
            chat_id=chat_id,
            target_date=target_date,
            is_checkin=True,
            config=config,
            storage=storage,
            sheets=sheets,
        )
        await callback.answer("🌙 Preview sent!")
        return

    await callback.answer()
