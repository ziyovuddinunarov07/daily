"""Telegram inline and reply keyboards with compact (<64 byte) CallbackData."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from bot.models import DaySummary, UserSettings

BTN_TODAY = "📋 Today's Chores"
BTN_CHECKIN = "✅ Daily Check-In"
BTN_STATS = "📊 Stats & Streak"
BTN_SETTINGS = "⚙️ Settings"


class ChoreCb(CallbackData, prefix="c"):
    """Task-level and checklist-level callback actions."""

    act: str  # "tog" | "all" | "none" | "sync" | "open" | "save" | "edit" | "day"
    tid: int = 0
    d: str = ""  # YYYYMMDD compact date
    v: str = "t"  # "t"=today, "c"=checkin, "h"=hourly


class NotifyCb(CallbackData, prefix="n"):
    """Quick actions on hourly notifications."""

    act: str  # "snz2" | "mute" | "test_h" | "test_c"
    d: str = ""


class SettingsCb(CallbackData, prefix="s"):
    """Interactive settings controls."""

    act: str  # "hr" | "win" | "chk" | "emp" | "done" | "snz2" | "unsnz" | "sync"


def _compact_date(d: date) -> str:
    return d.strftime("%Y%m%d")


def parse_compact_date(raw: str) -> date:
    return datetime.strptime(raw, "%Y%m%d").date()


def _truncate_label(text: str, max_len: int = 32) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_CHECKIN)],
            [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_SETTINGS)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def welcome_inline_keyboard(today: date, sheet_url: str) -> InlineKeyboardMarkup:
    d_str = _compact_date(today)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔔 Preview Hourly Briefing",
                    callback_data=NotifyCb(act="test_h", d=d_str).pack(),
                ),
                InlineKeyboardButton(
                    text="🌙 Preview 23:30 Check-In",
                    callback_data=NotifyCb(act="test_c", d=d_str).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📋 Open Today's Checklist",
                    callback_data=ChoreCb(act="open", d=d_str, v="t").pack(),
                ),
                InlineKeyboardButton(text="📄 Open Google Sheet", url=sheet_url),
            ],
        ]
    )


def hourly_briefing_keyboard(
    task_date: date,
    *,
    has_tasks: bool,
    sheet_url: str,
) -> InlineKeyboardMarkup:
    d_str = _compact_date(task_date)
    if has_tasks:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Tick / Check Off",
                        callback_data=ChoreCb(act="open", d=d_str, v="t").pack(),
                    ),
                    InlineKeyboardButton(
                        text="🔄 Refresh",
                        callback_data=ChoreCb(act="sync", d=d_str, v="h").pack(),
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="🔕 Snooze 2h",
                        callback_data=NotifyCb(act="snz2", d=d_str).pack(),
                    ),
                    InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
                ],
            ]
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 Check Sheet Again",
                    callback_data=ChoreCb(act="sync", d=d_str, v="h").pack(),
                ),
                InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
            ],
            [
                InlineKeyboardButton(
                    text="🔕 Mute Rest of Today",
                    callback_data=NotifyCb(act="mute", d=d_str).pack(),
                ),
            ],
        ]
    )


def checklist_keyboard(
    summary: DaySummary,
    *,
    view: str,
    sheet_url: str,
    confirmed: bool = False,
) -> InlineKeyboardMarkup:
    d_str = _compact_date(summary.task_date)
    rows: list[list[InlineKeyboardButton]] = []

    if confirmed:
        rows.append(
            [
                InlineKeyboardButton(
                    text="✏️ Edit Check-In",
                    callback_data=ChoreCb(act="edit", d=d_str, v="c").pack(),
                ),
                InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    for idx, task in enumerate(summary.tasks, start=1):
        icon = "✅" if task.done else "⬜"
        label = f"{idx}. {icon} {_truncate_label(task.title)}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=ChoreCb(act="tog", tid=task.id, d=d_str, v=view).pack(),
                )
            ]
        )

    if summary.tasks:
        all_done = summary.completed == summary.total
        bulk_btn = (
            InlineKeyboardButton(
                text="⬜ Untick All",
                callback_data=ChoreCb(act="none", d=d_str, v=view).pack(),
            )
            if all_done
            else InlineKeyboardButton(
                text="☑️ Tick All Done",
                callback_data=ChoreCb(act="all", d=d_str, v=view).pack(),
            )
        )
        rows.append(
            [
                bulk_btn,
                InlineKeyboardButton(
                    text="🔄 Sync Sheet",
                    callback_data=ChoreCb(act="sync", d=d_str, v=view).pack(),
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔄 Sync Sheet",
                    callback_data=ChoreCb(act="sync", d=d_str, v=view).pack(),
                ),
                InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
            ]
        )

    if view == "c":
        rows.append(
            [
                InlineKeyboardButton(
                    text="💾 Confirm & Save Day",
                    callback_data=ChoreCb(act="save", d=d_str, v="c").pack(),
                )
            ]
        )
    else:
        prev_d = _compact_date(summary.task_date - timedelta(days=1))
        next_d = _compact_date(summary.task_date + timedelta(days=1))
        rows.append(
            [
                InlineKeyboardButton(
                    text="◀️ Prev Day",
                    callback_data=ChoreCb(act="day", d=prev_d, v="t").pack(),
                ),
                InlineKeyboardButton(
                    text="📄 Sheet",
                    url=sheet_url,
                ),
                InlineKeyboardButton(
                    text="Next Day ▶️",
                    callback_data=ChoreCb(act="day", d=next_d, v="t").pack(),
                ),
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def settings_keyboard(
    settings: UserSettings,
    *,
    now: datetime,
    sheet_url: str,
) -> InlineKeyboardMarkup:
    hr_label = "🔔 Hourly Alerts: ON" if settings.hourly_enabled else "🔕 Hourly Alerts: OFF"
    win_label = f"🕒 Active Window: {settings.active_start_hour:02d}:00–{settings.active_end_hour:02d}:59"
    chk_label = f"🌙 Check-In Time: {settings.checkin_hour:02d}:{settings.checkin_minute:02d}"

    empty_labels = {
        "once": "📭 Empty Day: Once",
        "hourly": "📭 Empty Day: Every Hour",
        "off": "📭 Empty Day: Silent",
    }
    emp_label = empty_labels.get(settings.empty_day_mode, "📭 Empty Day: Once")
    done_label = (
        "🎉 100% Done: Congratulate"
        if settings.notify_when_all_done
        else "🎉 100% Done: Stay Quiet"
    )

    is_snoozed = settings.snoozed_until is not None and settings.snoozed_until > now
    snooze_row = (
        [
            InlineKeyboardButton(
                text="⏰ Resume Alerts Now",
                callback_data=SettingsCb(act="unsnz").pack(),
            )
        ]
        if is_snoozed
        else [
            InlineKeyboardButton(
                text="🔕 Snooze 2 Hours",
                callback_data=SettingsCb(act="snz2").pack(),
            )
        ]
    )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=hr_label, callback_data=SettingsCb(act="hr").pack())],
            [InlineKeyboardButton(text=win_label, callback_data=SettingsCb(act="win").pack())],
            [InlineKeyboardButton(text=chk_label, callback_data=SettingsCb(act="chk").pack())],
            [InlineKeyboardButton(text=emp_label, callback_data=SettingsCb(act="emp").pack())],
            [InlineKeyboardButton(text=done_label, callback_data=SettingsCb(act="done").pack())],
            snooze_row,
            [
                InlineKeyboardButton(
                    text="🔄 Force Sync Sheet",
                    callback_data=SettingsCb(act="sync").pack(),
                ),
                InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
            ],
        ]
    )
