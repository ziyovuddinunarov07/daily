"""Handlers for viewing chores, adding chores, ticking tasks, daily check-in, and analytics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import html
import logging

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
    format_add_date_picker_prompt,
    format_checklist,
    format_date_ddmm,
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
    add_chore_date_picker_keyboard,
    add_chore_input_keyboard,
    checklist_keyboard,
    hourly_briefing_keyboard,
    parse_compact_date,
)
from bot.models import DaySummary
from bot.services import (
    add_chores_to_sheet,
    parse_chore_input_lines,
    set_all_done_in_sheet,
    sync_user_day,
    sync_user_recent_history,
    toggle_task_in_sheet,
)
from bot.sheets import GoogleSheetClient, parse_sheet_date
from bot.storage import Storage

logger = logging.getLogger(__name__)
router = Router(name="chores")

_MENU_BUTTON_TEXTS = frozenset(
    {BTN_TODAY, BTN_ADD, BTN_CHECKIN, BTN_NEWS, BTN_STATS, BTN_SETTINGS}
)


@dataclass(slots=True)
class _PendingAddSession:
    selected_date: date | None
    awaiting_text: bool = False
    view: str = "t"
    prompt_message: Message | None = None


@dataclass(slots=True)
class _ViewedDayState:
    viewed_date: date
    message: Message | None = None
    view: str = "t"


_pending_add_sessions: dict[int, _PendingAddSession] = {}
_last_viewed_days: dict[int, _ViewedDayState] = {}


def clear_pending_add(chat_id: int) -> None:
    """Cancel any in-progress Add Chore session for chat_id."""
    _pending_add_sessions.pop(chat_id, None)


def set_pending_add(
    chat_id: int,
    target_date: date | None,
    *,
    awaiting_text: bool = True,
    view: str = "t",
    prompt_message: Message | None = None,
) -> None:
    """Update Add Chore session state for chat_id."""
    prev = _pending_add_sessions.get(chat_id)
    _pending_add_sessions[chat_id] = _PendingAddSession(
        selected_date=target_date,
        awaiting_text=awaiting_text,
        view=view,
        prompt_message=prompt_message or (prev.prompt_message if prev else None),
    )


def get_pending_add(chat_id: int) -> date | None:
    """Return active selected_date if chat_id has an in-progress Add Chore session."""
    session = _pending_add_sessions.get(chat_id)
    if session is None:
        return None
    return session.selected_date


def has_pending_add_session(chat_id: int) -> bool:
    """Return True if chat_id is either picking a date or typing chores to add."""
    return chat_id in _pending_add_sessions


def record_viewed_day(
    chat_id: int,
    viewed_date: date,
    *,
    message: Message | None = None,
    view: str = "t",
) -> None:
    """Track the user's currently viewed chore list date so adding chores can refresh it when matching."""
    _last_viewed_days[chat_id] = _ViewedDayState(
        viewed_date=viewed_date,
        message=message,
        view=view,
    )


def _format_sync_alert(err: str) -> str:
    """Format a concise (<200 char) callback error alert for Telegram show_alert=True."""
    cleaned = " ".join(err.split()).strip() or "Could not reach Google Sheets."
    prefix = "⚠️ Sync failed: "
    budget = 195 - len(prefix)
    if len(cleaned) > budget:
        cleaned = cleaned[: budget - 1].rstrip() + "…"
    return f"{prefix}{cleaned}"


async def _safe_edit_message(
    message: Message,
    text: str,
    *,
    reply_markup: object = None,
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


def _render_day_card(
    summary: DaySummary,
    *,
    view: str,
    config: Config,
    storage: Storage,
    chat_id: int,
    now: datetime,
    from_cache: bool = False,
    existing_message_text: str | None = None,
) -> tuple[str, object]:
    if view in {"h", "hp"}:
        is_picking = view == "hp" and summary.total > 0
        preserved_sentence = extract_hourly_push_sentence(existing_message_text)
        text = format_hourly_briefing(
            summary,
            now,
            from_cache=from_cache,
            push_sentence=preserved_sentence,
            chat_id=chat_id,
            storage=storage,
        )
        markup = hourly_briefing_keyboard(
            summary.task_date,
            has_tasks=summary.total > 0,
            sheet_url=config.sheet_edit_url,
            summary=summary,
            picking=is_picking,
        )
        return text, markup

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
    return text, markup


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
    sent = await message.answer(text, reply_markup=markup, disable_web_page_preview=True)
    record_viewed_day(chat_id, target_date, message=sent or message, view=view)


async def _handle_added_chores_reply(
    message: Message,
    *,
    chat_id: int,
    target_date: date,
    raw_input: str,
    config: Config,
    storage: Storage,
    sheets: GoogleSheetClient,
    prompt_message: Message | None = None,
) -> bool:
    """Parse submitted chore lines, write them into Google Sheets, confirm, and refresh viewed day if matching."""
    items = parse_chore_input_lines(raw_input)
    if not items:
        await message.answer("🔸 Please type at least one non-empty chore line (or tap ❌ Cancel).")
        return False

    created, err = await add_chores_to_sheet(
        sheets, storage, chat_id, target_date, items
    )
    clear_pending_add(chat_id)

    if prompt_message is not None:
        try:
            await prompt_message.edit_text(
                f"➕ <b>Add Chore — {format_date_ddmm(target_date)}</b>",
                reply_markup=None,
            )
        except Exception:
            pass

    if err is not None:
        await message.answer(
            f"⚠️ <b>Could not write chore(s) to Google Sheet:</b>\n"
            f"<i>{html.escape(err)}</i>"
        )
        return True

    count = len(created)
    ddmm = format_date_ddmm(target_date)
    confirm_banner = f"{ICON_DONE} <b>Added {count} chore(s) to {ddmm} in Google Sheet.</b>"

    now = datetime.now(config.tz)
    today = now.date()
    viewed_state = _last_viewed_days.get(chat_id)
    currently_viewed_date = viewed_state.viewed_date if viewed_state is not None else today

    if target_date == currently_viewed_date:
        summary = storage.get_day_summary(chat_id, target_date)
        if viewed_state is not None and viewed_state.message is not None:
            refreshed_text, refreshed_markup = _render_day_card(
                summary,
                view=viewed_state.view,
                config=config,
                storage=storage,
                chat_id=chat_id,
                now=now,
                existing_message_text=getattr(viewed_state.message, "text", None),
            )
            try:
                await _safe_edit_message(
                    viewed_state.message,
                    refreshed_text,
                    reply_markup=refreshed_markup,
                )
            except Exception:
                pass

        checklist_html = format_checklist(summary, is_checkin=False, confirmed=False)
        markup = checklist_keyboard(
            summary,
            view="t",
            sheet_url=config.sheet_edit_url,
            confirmed=False,
        )
        sent = await message.answer(
            f"{confirm_banner}\n\n{checklist_html}",
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        record_viewed_day(chat_id, target_date, message=sent or message, view="t")
    else:
        await message.answer(confirm_banner, disable_web_page_preview=True)

    return True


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

    # Support inline `/add ...` or `/add 22.12 ...` shortcut
    if raw_text.lower().startswith("/add"):
        remainder = raw_text[4:].strip()
        if remainder.startswith("@"):
            parts_cmd = remainder.split(maxsplit=1)
            remainder = parts_cmd[1].strip() if len(parts_cmd) > 1 else ""

        if remainder:
            clear_pending_add(message.chat.id)
            target_date = today
            first_line, *other_lines = remainder.splitlines()
            tokens = first_line.strip().split(maxsplit=1)
            if len(tokens) == 2:
                maybe_date = parse_sheet_date(tokens[0], today)
                if maybe_date is not None:
                    target_date = maybe_date
                    remainder = "\n".join([tokens[1], *other_lines])
            elif len(tokens) == 1 and other_lines:
                maybe_date = parse_sheet_date(tokens[0], today)
                if maybe_date is not None:
                    target_date = maybe_date
                    remainder = "\n".join(other_lines)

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

    sent = await message.answer(
        format_add_date_picker_prompt(today),
        reply_markup=add_chore_date_picker_keyboard(today),
    )
    set_pending_add(
        message.chat.id,
        None,
        awaiting_text=False,
        view="t",
        prompt_message=sent,
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message) -> None:
    if has_pending_add_session(message.chat.id):
        session = _pending_add_sessions.get(message.chat.id)
        clear_pending_add(message.chat.id)
        if session and session.prompt_message is not None:
            try:
                await session.prompt_message.edit_text("❌ Cancelled.", reply_markup=None)
            except Exception:
                pass
        await message.answer("❌ Cancelled.")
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
    and m.chat.id in _pending_add_sessions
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
    session = _pending_add_sessions.get(message.chat.id)
    if session is None:
        return
    if not session.awaiting_text or session.selected_date is None:
        await message.answer(
            "📅 Please select a day from the date picker above first, or tap ❌ Cancel."
        )
        return

    await _handle_added_chores_reply(
        message,
        chat_id=message.chat.id,
        target_date=session.selected_date,
        raw_input=message.text or "",
        config=config,
        storage=storage,
        sheets=sheets,
        prompt_message=session.prompt_message,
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
        record_viewed_day(chat_id, target_date, message=callback.message, view=view)
        preselected = target_date if target_date != today else None
        month_start = date(target_date.year, target_date.month, 1)
        sent = await callback.message.answer(
            format_add_date_picker_prompt(today, month_start=month_start),
            reply_markup=add_chore_date_picker_keyboard(
                today,
                selected_date=preselected,
                month_start=month_start,
                view=view,
            ),
        )
        set_pending_add(
            chat_id,
            preselected,
            awaiting_text=False,
            view=view,
            prompt_message=sent,
        )
        await callback.answer()
        return

    if act == "add_m":
        session = _pending_add_sessions.get(chat_id)
        selected = session.selected_date if session else None
        month_start = date(target_date.year, target_date.month, 1)
        set_pending_add(
            chat_id,
            selected,
            awaiting_text=False,
            view=view,
            prompt_message=callback.message,
        )
        await _safe_edit_message(
            callback.message,
            format_add_date_picker_prompt(today, month_start=month_start),
            reply_markup=add_chore_date_picker_keyboard(
                today,
                selected_date=selected,
                month_start=month_start,
                view=view,
            ),
        )
        await callback.answer()
        return

    if act == "add_cal":
        month_start = date(target_date.year, target_date.month, 1)
        set_pending_add(
            chat_id,
            target_date,
            awaiting_text=False,
            view=view,
            prompt_message=callback.message,
        )
        await _safe_edit_message(
            callback.message,
            format_add_date_picker_prompt(today, month_start=month_start),
            reply_markup=add_chore_date_picker_keyboard(
                today,
                selected_date=target_date,
                month_start=month_start,
                view=view,
            ),
        )
        await callback.answer()
        return

    if act == "add_d":
        set_pending_add(
            chat_id,
            target_date,
            awaiting_text=True,
            view=view,
            prompt_message=callback.message,
        )
        await _safe_edit_message(
            callback.message,
            format_add_chore_prompt(target_date, today),
            reply_markup=add_chore_input_keyboard(target_date, view=view),
        )
        await callback.answer(f"Date: {format_date_ddmm(target_date)}")
        return

    if act == "add_x":
        clear_pending_add(chat_id)
        try:
            await callback.message.edit_text("❌ Cancelled.", reply_markup=None)
        except TelegramBadRequest:
            pass
        await callback.answer("Cancelled")
        return

    if act == "tog":
        updated, err = await toggle_task_in_sheet(
            sheets, storage, chat_id, callback_data.tid
        )
        if err is not None:
            await callback.answer(_format_sync_alert(err), show_alert=True)
            return
        if updated is None:
            sync_res = await sync_user_day(
                sheets, storage, chat_id, target_date, force=True
            )
            if sync_res.error:
                await callback.answer(
                    _format_sync_alert(sync_res.error), show_alert=True
                )
                return
            from_cache = sync_res.from_cache
            toast = "🔄 Task list refreshed from Google Sheet"
        else:
            toast = (
                f"{ICON_DONE} Done • Synced to Sheet"
                if updated.done
                else f"{ICON_PENDING} Pending • Synced to Sheet"
            )
    elif act == "all":
        _, err = await set_all_done_in_sheet(
            sheets, storage, chat_id, target_date, done=True
        )
        if err is not None:
            await callback.answer(_format_sync_alert(err), show_alert=True)
            return
        toast = f"{ICON_DONE} All tasks completed in Google Sheet!"
    elif act == "none":
        _, err = await set_all_done_in_sheet(
            sheets, storage, chat_id, target_date, done=False
        )
        if err is not None:
            await callback.answer(_format_sync_alert(err), show_alert=True)
            return
        toast = f"{ICON_PENDING} All tasks reset in Google Sheet"
    elif act in {"sync", "day", "open", "pick"}:
        sync_res = await sync_user_day(
            sheets,
            storage,
            chat_id,
            target_date,
            force=(act in {"sync", "day", "open"}),
            authoritative=True if act == "sync" else None,
        )
        if act == "sync" and sync_res.error:
            await callback.answer(
                _format_sync_alert(sync_res.error), show_alert=True
            )
            return
        from_cache = sync_res.from_cache
        if act == "sync":
            toast = "🔄 Synced with Google Sheet!"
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
        record_viewed_day(chat_id, target_date, message=callback.message, view="c")
        await callback.answer("💾 Check-in saved!")
        return
    elif act == "edit":
        view = "c"

    summary = storage.get_day_summary(chat_id, target_date)
    effective_view = view
    if view in {"h", "hp"}:
        is_picking = (view == "hp" or act == "pick") and act != "collapse" and summary.total > 0
        effective_view = "hp" if is_picking else "h"

    text, markup = _render_day_card(
        summary,
        view=effective_view,
        config=config,
        storage=storage,
        chat_id=chat_id,
        now=now,
        from_cache=from_cache,
        existing_message_text=callback.message.text,
    )
    record_viewed_day(
        chat_id, target_date, message=callback.message, view=effective_view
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
        sent = await callback.message.answer(
            text, reply_markup=markup, disable_web_page_preview=True
        )
        record_viewed_day(chat_id, target_date, message=sent, view="h")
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
