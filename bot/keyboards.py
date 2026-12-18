"""Telegram inline and reply keyboards with compact (<64 byte) CallbackData."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from bot.formatter import ICON_DONE, ICON_PENDING
from bot.models import DaySummary, UserSettings

BTN_TODAY = "📋 Today's Chores"
BTN_ADD = "➕ Add Chore"
BTN_CHECKIN = "🌙 Daily Check-In"
BTN_NEWS = "📰 News"
BTN_STATS = "📊 Stats & Streak"
BTN_SETTINGS = "⚙️ Settings"


class ChoreCb(CallbackData, prefix="c"):
    """Task-level and checklist-level callback actions."""

    act: str  # "tog" | "all" | "none" | "sync" | "open" | "save" | "edit" | "day" | "add" | "add_d" | "add_m" | "add_cal" | "add_x"
    tid: int = 0
    d: str = ""  # YYYYMMDD compact date
    v: str = "t"  # "t"=today, "c"=checkin, "h"=hourly, "hp"=hourly-picker


class NotifyCb(CallbackData, prefix="n"):
    """Quick actions on hourly notifications."""

    act: str  # "snz2" | "mute" | "test_h" | "test_c"
    d: str = ""


class SettingsCb(CallbackData, prefix="s"):
    """Interactive settings controls."""

    act: str  # "hr" | "win" | "chk" | "emp" | "done" | "snz2" | "unsnz" | "sync"


class NewsCb(CallbackData, prefix="nw"):
    """Interactive World News navigation, pagination, and refresh callbacks."""

    act: str  # "menu" | "cat" | "page" | "ref" | "home" | "noop"
    cat: str = ""
    p: int = 1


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
            [KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_ADD)],
            [KeyboardButton(text=BTN_CHECKIN), KeyboardButton(text=BTN_NEWS)],
            [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_SETTINGS)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def add_chore_date_picker_keyboard(
    today: date,
    *,
    selected_date: date | None = None,
    month_start: date | None = None,
    view: str = "t",
    columns: int = 4,
) -> InlineKeyboardMarkup:
    """Build a calendar grid showing all remaining days of the month (today..month_end), or full future month."""
    if month_start is None or (month_start.year, month_start.month) <= (
        today.year,
        today.month,
    ):
        active_month = date(today.year, today.month, 1)
    else:
        active_month = date(month_start.year, month_start.month, 1)

    is_current_month = (active_month.year, active_month.month) == (
        today.year,
        today.month,
    )
    first_day_num = today.day if is_current_month else 1
    last_day_num = calendar.monthrange(active_month.year, active_month.month)[1]

    day_buttons: list[InlineKeyboardButton] = []
    for day_num in range(first_day_num, last_day_num + 1):
        d = date(active_month.year, active_month.month, day_num)
        ddmm = f"{d.day:02d}.{d.month:02d}"
        if selected_date is not None and d == selected_date:
            label = f"✅ {ddmm}"
        elif d == today:
            label = f"{ICON_DONE} {ddmm}"
        else:
            label = ddmm
        day_buttons.append(
            InlineKeyboardButton(
                text=label,
                callback_data=ChoreCb(act="add_d", d=_compact_date(d), v=view).pack(),
            )
        )

    col_count = max(1, min(5, columns))
    rows: list[list[InlineKeyboardButton]] = [
        day_buttons[idx : idx + col_count]
        for idx in range(0, len(day_buttons), col_count)
    ]

    next_month = (
        date(active_month.year + 1, 1, 1)
        if active_month.month == 12
        else date(active_month.year, active_month.month + 1, 1)
    )
    cancel_ref = _compact_date(selected_date or today)

    if is_current_month:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Next Month ▶",
                    callback_data=ChoreCb(
                        act="add_m", d=_compact_date(next_month), v=view
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="❌ Cancel",
                    callback_data=ChoreCb(act="add_x", d=cancel_ref, v=view).pack(),
                ),
            ]
        )
    else:
        prev_month = (
            date(active_month.year - 1, 12, 1)
            if active_month.month == 1
            else date(active_month.year, active_month.month - 1, 1)
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="◀ Prev Month",
                    callback_data=ChoreCb(
                        act="add_m", d=_compact_date(prev_month), v=view
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="Next Month ▶",
                    callback_data=ChoreCb(
                        act="add_m", d=_compact_date(next_month), v=view
                    ).pack(),
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="❌ Cancel",
                    callback_data=ChoreCb(act="add_x", d=cancel_ref, v=view).pack(),
                )
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def add_chore_input_keyboard(
    target_date: date,
    *,
    view: str = "t",
) -> InlineKeyboardMarkup:
    """Build controls shown while waiting for the user to type chore lines for target_date."""
    d_str = _compact_date(target_date)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="◀ Change Date",
                    callback_data=ChoreCb(act="add_cal", d=d_str, v=view).pack(),
                ),
                InlineKeyboardButton(
                    text="❌ Cancel",
                    callback_data=ChoreCb(act="add_x", d=d_str, v=view).pack(),
                ),
            ]
        ]
    )


def add_chore_keyboard(target_date: date, today: date) -> InlineKeyboardMarkup:
    """Backward-compatible helper returning the remaining-month date picker grid."""
    selected = target_date if target_date != today else None
    month_start = date(target_date.year, target_date.month, 1)
    return add_chore_date_picker_keyboard(
        today,
        selected_date=selected,
        month_start=month_start,
    )


def welcome_inline_keyboard(today: date, sheet_url: str) -> InlineKeyboardMarkup:
    d_str = _compact_date(today)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Today's Chores",
                    callback_data=ChoreCb(act="open", d=d_str, v="t").pack(),
                ),
                InlineKeyboardButton(
                    text="➕ Add Chore",
                    callback_data=ChoreCb(act="add", d=d_str, v="t").pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔔 Preview Hourly",
                    callback_data=NotifyCb(act="test_h", d=d_str).pack(),
                ),
                InlineKeyboardButton(
                    text="🌙 Preview Check-In",
                    callback_data=NotifyCb(act="test_c", d=d_str).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📰 World News",
                    callback_data=NewsCb(act="menu").pack(),
                ),
                InlineKeyboardButton(text="📄 Open Sheet", url=sheet_url),
            ],
        ]
    )


def hourly_briefing_keyboard(
    task_date: date,
    *,
    has_tasks: bool,
    sheet_url: str,
    summary: DaySummary | None = None,
    picking: bool = False,
) -> InlineKeyboardMarkup:
    d_str = _compact_date(task_date)
    if has_tasks and picking and summary is not None and summary.tasks:
        rows: list[list[InlineKeyboardButton]] = []
        for idx, task in enumerate(summary.tasks, start=1):
            icon = ICON_DONE if task.done else ICON_PENDING
            label = f"{idx}. {icon} {_truncate_label(task.title)}"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=label,
                        callback_data=ChoreCb(act="tog", tid=task.id, d=d_str, v="hp").pack(),
                    )
                ]
            )
        all_done = summary.completed == summary.total
        bulk_btn = (
            InlineKeyboardButton(
                text=f"{ICON_PENDING} Untick All",
                callback_data=ChoreCb(act="none", d=d_str, v="hp").pack(),
            )
            if all_done
            else InlineKeyboardButton(
                text=f"{ICON_DONE} Complete All",
                callback_data=ChoreCb(act="all", d=d_str, v="hp").pack(),
            )
        )
        rows.append(
            [
                bulk_btn,
                InlineKeyboardButton(
                    text="➕ Add",
                    callback_data=ChoreCb(act="add", d=d_str, v="hp").pack(),
                ),
                InlineKeyboardButton(
                    text="✔️ Done",
                    callback_data=ChoreCb(act="collapse", d=d_str, v="h").pack(),
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔄 Refresh",
                    callback_data=ChoreCb(act="sync", d=d_str, v="hp").pack(),
                ),
                InlineKeyboardButton(
                    text="🔕 Snooze 2h",
                    callback_data=NotifyCb(act="snz2", d=d_str).pack(),
                ),
                InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    if has_tasks:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"{ICON_DONE} Check Tasks",
                        callback_data=ChoreCb(act="pick", d=d_str, v="h").pack(),
                    ),
                    InlineKeyboardButton(
                        text="➕ Add Chore",
                        callback_data=ChoreCb(act="add", d=d_str, v="h").pack(),
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="🔄 Refresh",
                        callback_data=ChoreCb(act="sync", d=d_str, v="h").pack(),
                    ),
                    InlineKeyboardButton(
                        text="🔕 Snooze 2h",
                        callback_data=NotifyCb(act="snz2", d=d_str).pack(),
                    ),
                    InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
                ],
            ]
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Add Chore",
                    callback_data=ChoreCb(act="add", d=d_str, v="h").pack(),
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
                InlineKeyboardButton(
                    text="🔕 Mute Today",
                    callback_data=NotifyCb(act="mute", d=d_str).pack(),
                ),
                InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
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
                InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
            ]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    for idx, task in enumerate(summary.tasks, start=1):
        icon = ICON_DONE if task.done else ICON_PENDING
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
                text=f"{ICON_PENDING} Untick All",
                callback_data=ChoreCb(act="none", d=d_str, v=view).pack(),
            )
            if all_done
            else InlineKeyboardButton(
                text=f"{ICON_DONE} Complete All",
                callback_data=ChoreCb(act="all", d=d_str, v=view).pack(),
            )
        )
        rows.append(
            [
                bulk_btn,
                InlineKeyboardButton(
                    text="➕ Add",
                    callback_data=ChoreCb(act="add", d=d_str, v=view).pack(),
                ),
                InlineKeyboardButton(
                    text="🔄 Sync",
                    callback_data=ChoreCb(act="sync", d=d_str, v=view).pack(),
                ),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="➕ Add Chore",
                    callback_data=ChoreCb(act="add", d=d_str, v=view).pack(),
                ),
                InlineKeyboardButton(
                    text="🔄 Sync",
                    callback_data=ChoreCb(act="sync", d=d_str, v=view).pack(),
                ),
            ]
        )

    if view == "c":
        rows.append(
            [
                InlineKeyboardButton(
                    text="💾 Save Check-In",
                    callback_data=ChoreCb(act="save", d=d_str, v="c").pack(),
                ),
                InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
            ]
        )
    else:
        prev_d = _compact_date(summary.task_date - timedelta(days=1))
        next_d = _compact_date(summary.task_date + timedelta(days=1))
        rows.append(
            [
                InlineKeyboardButton(
                    text="◀️ Prev",
                    callback_data=ChoreCb(act="day", d=prev_d, v="t").pack(),
                ),
                InlineKeyboardButton(
                    text="📄 Sheet",
                    url=sheet_url,
                ),
                InlineKeyboardButton(
                    text="Next ▶️",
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
    two_way_enabled: bool = False,
) -> InlineKeyboardMarkup:
    hr_label = "🔔 Hourly Alerts: ON" if settings.hourly_enabled else "🔕 Hourly Alerts: OFF"
    win_label = f"🕒 Active Window: {settings.active_start_hour:02d}:00–{settings.active_end_hour:02d}:00"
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

    link_label = (
        "🔗 2-Way Sheet Sync: Active"
        if two_way_enabled
        else "🔗 Connect 2-Way Sheet Sync"
    )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=link_label, callback_data=SettingsCb(act="link").pack())],
            [InlineKeyboardButton(text=hr_label, callback_data=SettingsCb(act="hr").pack())],
            [InlineKeyboardButton(text=win_label, callback_data=SettingsCb(act="win").pack())],
            [InlineKeyboardButton(text=chk_label, callback_data=SettingsCb(act="chk").pack())],
            [InlineKeyboardButton(text=emp_label, callback_data=SettingsCb(act="emp").pack())],
            [InlineKeyboardButton(text=done_label, callback_data=SettingsCb(act="done").pack())],
            snooze_row,
            [
                InlineKeyboardButton(
                    text="🔄 Force Sync",
                    callback_data=SettingsCb(act="sync").pack(),
                ),
                InlineKeyboardButton(text="📄 Sheet", url=sheet_url),
            ],
        ]
    )


def news_dashboard_keyboard() -> InlineKeyboardMarkup:
    """Main News dashboard menu (strictly in-Telegram callbacks, zero external browser URLs)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔥 Breaking News",
                    callback_data=NewsCb(act="cat", cat="breaking", p=1).pack(),
                ),
                InlineKeyboardButton(
                    text="📰 Latest News",
                    callback_data=NewsCb(act="cat", cat="latest", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🌍 Top World News",
                    callback_data=NewsCb(act="cat", cat="world", p=1).pack(),
                ),
                InlineKeyboardButton(
                    text="💰 Economy & Finance",
                    callback_data=NewsCb(act="cat", cat="economy", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="💼 Business & Markets",
                    callback_data=NewsCb(act="cat", cat="business", p=1).pack(),
                ),
                InlineKeyboardButton(
                    text="⚔️ Wars & Conflicts",
                    callback_data=NewsCb(act="cat", cat="conflicts", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🏛 Politics & Government",
                    callback_data=NewsCb(act="cat", cat="politics", p=1).pack(),
                ),
                InlineKeyboardButton(
                    text="⚽ Sports",
                    callback_data=NewsCb(act="cat", cat="sports", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🤖 Technology & Artificial Intelligence",
                    callback_data=NewsCb(act="cat", cat="tech", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔬 Science & Innovation",
                    callback_data=NewsCb(act="cat", cat="science", p=1).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔄 Refresh",
                    callback_data=NewsCb(act="dref").pack(),
                ),
                InlineKeyboardButton(
                    text="🏠 Back to Main Menu",
                    callback_data=NewsCb(act="home").pack(),
                ),
            ],
        ]
    )


def news_feed_keyboard(
    category_key: str,
    *,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    """Interactive pagination, refresh, and navigation controls for a News category."""
    rows: list[list[InlineKeyboardButton]] = []

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text="⬅️ Previous",
                    callback_data=NewsCb(act="page", cat=category_key, p=page - 1).pack(),
                )
            )
        nav_row.append(
            InlineKeyboardButton(
                text=f"📄 {page}/{total_pages}",
                callback_data=NewsCb(act="noop", cat=category_key, p=page).pack(),
            )
        )
        if page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text="Next ➡️",
                    callback_data=NewsCb(act="page", cat=category_key, p=page + 1).pack(),
                )
            )
        rows.append(nav_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="🔄 Refresh",
                callback_data=NewsCb(act="ref", cat=category_key, p=1).pack(),
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="📰 Categories",
                callback_data=NewsCb(act="menu").pack(),
            ),
            InlineKeyboardButton(
                text="🏠 Back to Main Menu",
                callback_data=NewsCb(act="home").pack(),
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
