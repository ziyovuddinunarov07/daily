"""HTML message formatters for premium Telegram UX."""

from __future__ import annotations

import html
from datetime import date, datetime

from bot.models import ChoreTask, DaySummary, UserSettings

_CATEGORY_ICONS = {
    "learning": "📚",
    "study": "📚",
    "education": "🎓",
    "health": "💪",
    "fitness": "🏃",
    "sport": "🏃",
    "work": "💼",
    "business": "🚀",
    "finance": "💰",
    "personal": "🌿",
    "reading": "📖",
    "home": "🏠",
    "content": "🎬",
}


def category_icon(category: str) -> str:
    cleaned = category.strip().lower()
    for key, icon in _CATEGORY_ICONS.items():
        if key in cleaned:
            return icon
    return "🏷️"


def progress_bar(completed: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "⬜" * width + " 0%"
    ratio = max(0.0, min(1.0, completed / total))
    filled = round(ratio * width)
    percent = round(ratio * 100)
    bar = "🟩" * filled + "⬜" * (width - filled)
    return f"{bar} <b>{percent}%</b> ({completed}/{total})"


def format_date_long(d: date) -> str:
    return d.strftime("%A, %d %B %Y")


def format_date_short(d: date) -> str:
    return f"{d.day}.{d.month:02d}"


def _format_task_line(idx: int, task: ChoreTask, *, strike_done: bool = True) -> str:
    icon = "✅" if task.done else "⬜"
    safe_title = html.escape(task.title)
    if task.done and strike_done:
        title_part = f"<s>{safe_title}</s>"
    else:
        title_part = f"<b>{safe_title}</b>" if not task.done else safe_title

    cat_part = ""
    if task.category.strip():
        cat_icon = category_icon(task.category)
        cat_part = f"  <i>[{cat_icon} {html.escape(task.category.strip())}]</i>"

    return f"{idx}. {icon} {title_part}{cat_part}"


def format_welcome(
    *,
    first_name: str,
    summary: DaySummary,
    tz_name: str,
    checkin_time: str,
    chat_id: int,
    from_cache: bool = False,
) -> str:
    name = html.escape(first_name or "there")
    today_label = format_date_long(summary.task_date)
    sheet_status = "⚠️ Cached mode (Google Sheet unreachable)" if from_cache else "🟢 Connected & synced live"

    if summary.total == 0:
        today_block = (
            f"📭 No tasks are written for <b>{format_date_short(summary.task_date)}</b> yet.\n"
            f"<i>Add your tasks in the Google Sheet anytime — I sync automatically every hour!</i>"
        )
    else:
        today_block = (
            f"📋 <b>Today's Snapshot:</b> {summary.completed}/{summary.total} completed\n"
            f"{progress_bar(summary.completed, summary.total)}"
        )

    return (
        f"✨ <b>Welcome, {name}!</b>\n\n"
        f"I'm your <b>Daily Chores Assistant</b>, connected to your Google Sheet.\n\n"
        f"📅 <b>Today:</b> {today_label}\n"
        f"🔗 <b>Sheet Status:</b> {sheet_status}\n"
        f"⏰ <b>Hourly Briefing:</b> Every hour on the hour (<code>{html.escape(tz_name)}</code>)\n"
        f"🌙 <b>Evening Check-In:</b> Daily at <b>{html.escape(checkin_time)}</b>\n"
        f"🆔 <b>Your Chat ID:</b> <code>{chat_id}</code>\n\n"
        f"{today_block}\n\n"
        f"Use the buttons below anytime to view today's tasks, check items off, "
        f"review stats, or tune your schedule."
    )


def format_hourly_briefing(
    summary: DaySummary,
    now: datetime,
    *,
    from_cache: bool = False,
) -> str:
    hour = now.hour
    if 5 <= hour < 12:
        greeting = "☀️ <b>Good Morning — Hourly Focus</b>"
    elif 12 <= hour < 17:
        greeting = "🌤 <b>Afternoon Check-In</b>"
    elif 17 <= hour < 21:
        greeting = "🌆 <b>Evening Push</b>"
    else:
        greeting = "🌙 <b>Night Focus</b>"

    header = (
        f"{greeting}\n"
        f"🕒 <b>{now.strftime('%H:%M')}</b>  •  {format_date_long(summary.task_date)}"
    )
    cache_note = "\n<i>⚠️ Offline cache (Google Sheet temporarily unavailable)</i>" if from_cache else ""

    if summary.total == 0:
        return (
            f"{header}{cache_note}\n\n"
            f"📭 <b>No chores found for {format_date_short(summary.task_date)}</b> in your Google Sheet.\n\n"
            f"<i>Write today's tasks in your sheet under Day <code>{format_date_short(summary.task_date)}</code> "
            f"and I'll pick them up automatically on the next hour!</i>"
        )

    pending_tasks = [t for t in summary.tasks if not t.done]
    done_tasks = [t for t in summary.tasks if t.done]

    lines = [
        header + cache_note,
        "",
        progress_bar(summary.completed, summary.total),
        "",
    ]

    if pending_tasks:
        lines.append(f"🎯 <b>What to do today ({len(pending_tasks)} remaining):</b>")
        for idx, task in enumerate(summary.tasks, start=1):
            if not task.done:
                lines.append(_format_task_line(idx, task, strike_done=False))
    else:
        lines.append("🎉 <b>All chores for today are done!</b>")

    if done_tasks and pending_tasks:
        lines.append("")
        lines.append(f"✅ <b>Already completed ({len(done_tasks)}):</b>")
        for task in done_tasks:
            lines.append(f"• <s>{html.escape(task.title)}</s>")

    lines.append("")
    if pending_tasks:
        lines.append("<i>Tap “✅ Tick / Check Off” below as soon as you finish one!</i>")
    else:
        lines.append("<i>Great job staying consistent today.</i>")

    return "\n".join(lines)


def format_checklist(
    summary: DaySummary,
    *,
    is_checkin: bool = False,
    confirmed: bool = False,
    from_cache: bool = False,
) -> str:
    date_long = format_date_long(summary.task_date)
    cache_note = "\n<i>⚠️ Showing cached tasks (Google Sheet unreachable)</i>" if from_cache else ""

    if confirmed:
        if summary.total == 0:
            rating = "📭 No tasks were scheduled for today."
        elif summary.percent == 100:
            rating = "🏆 <b>Flawless execution! 100% completed!</b>"
        elif summary.percent >= 70:
            rating = "🔥 <b>Strong day! Great consistency!</b>"
        elif summary.percent >= 40:
            rating = "💪 <b>Solid progress made today!</b>"
        else:
            rating = "🌱 <b>Day logged. Tomorrow is a fresh start!</b>"

        lines = [
            f"💾 <b>Daily Check-In Saved — {date_long}</b>{cache_note}",
            "",
            progress_bar(summary.completed, summary.total),
            "",
            rating,
        ]
        if summary.tasks:
            lines.append("")
            for idx, task in enumerate(summary.tasks, start=1):
                lines.append(_format_task_line(idx, task, strike_done=True))
        return "\n".join(lines)

    if is_checkin:
        header = (
            f"🌙 <b>Daily Check-In — {date_long}</b>{cache_note}\n"
            f"<i>Which of today's chores did you complete? Tap the buttons below to tick them:</i>"
        )
    else:
        header = f"📋 <b>Chores for {date_long}</b>{cache_note}"

    if summary.total == 0:
        return (
            f"{header}\n\n"
            f"📭 <b>No tasks listed for <code>{format_date_short(summary.task_date)}</code>.</b>\n"
            f"<i>Add rows under <code>{format_date_short(summary.task_date)}</code> in your Google Sheet and tap Sync.</i>"
        )

    lines = [
        header,
        "",
        progress_bar(summary.completed, summary.total),
        "",
    ]
    for idx, task in enumerate(summary.tasks, start=1):
        lines.append(_format_task_line(idx, task, strike_done=True))

    if not is_checkin:
        lines.append("")
        lines.append("<i>Tap any task button below to toggle ✅ / ⬜.</i>")

    return "\n".join(lines)


def format_stats(
    *,
    summaries: list[DaySummary],
    streak: int,
    total_done: int,
    total_tasks: int,
) -> str:
    overall_pct = round((total_done / total_tasks) * 100) if total_tasks else 0

    lines = [
        "📊 <b>Productivity Analytics &amp; Streak</b>",
        "",
        f"🔥 <b>Current Streak:</b> {streak} day{'s' if streak != 1 else ''}",
        f"✅ <b>All-Time Tracked:</b> {total_done}/{total_tasks} tasks (<b>{overall_pct}%</b>)",
        "",
        "📅 <b>Last 7 Days:</b>",
    ]

    active_days = 0
    for s in summaries:
        day_label = f"{s.task_date.strftime('%a')} {format_date_short(s.task_date)}"
        if s.total == 0:
            lines.append(f"• <code>{day_label}</code>  —  <i>no tasks</i>")
        else:
            active_days += 1
            mini_bar = progress_bar(s.completed, s.total, width=6)
            lines.append(f"• <code>{day_label}</code>  {mini_bar}")

    # Category breakdown across the 7-day window
    cat_counts: dict[str, tuple[int, int]] = {}
    for s in summaries:
        for t in s.tasks:
            cat = t.category.strip() or "General"
            done_cnt, tot_cnt = cat_counts.get(cat, (0, 0))
            cat_counts[cat] = (done_cnt + (1 if t.done else 0), tot_cnt + 1)

    if cat_counts and active_days > 0:
        lines.append("")
        lines.append("🏷️ <b>7-Day Categories:</b>")
        for cat, (done_cnt, tot_cnt) in sorted(
            cat_counts.items(), key=lambda item: item[1][1], reverse=True
        )[:6]:
            icon = category_icon(cat)
            pct = round((done_cnt / tot_cnt) * 100) if tot_cnt else 0
            lines.append(f"• {icon} <b>{html.escape(cat)}</b>: {done_cnt}/{tot_cnt} ({pct}%)")

    return "\n".join(lines)


def format_settings(
    settings: UserSettings,
    *,
    tz_name: str,
    now: datetime,
    two_way_enabled: bool,
) -> str:
    hourly_status = "🟢 ON" if settings.hourly_enabled else "🔴 OFF"
    window_str = f"{settings.active_start_hour:02d}:00 – {settings.active_end_hour:02d}:59"
    checkin_str = f"{settings.checkin_hour:02d}:{settings.checkin_minute:02d}"

    empty_map = {
        "once": "Once (first empty hour)",
        "hourly": "Every hour",
        "off": "Off (silent)",
    }
    empty_str = empty_map.get(settings.empty_day_mode, settings.empty_day_mode)
    all_done_str = "Congratulate every hour" if settings.notify_when_all_done else "Silent once 100% done"

    if settings.snoozed_until and settings.snoozed_until > now:
        snooze_str = f"🔕 Snoozed until <b>{settings.snoozed_until.strftime('%H:%M (%d.%m)')}</b>"
    else:
        snooze_str = "🔔 Not snoozed"

    two_way_str = "🟢 Active (Apps Script)" if two_way_enabled else "🟡 Read-only (ticks saved in bot DB)"

    return (
        "⚙️ <b>Bot Settings &amp; Preferences</b>\n\n"
        f"🔔 <b>Hourly Reminders:</b> {hourly_status}\n"
        f"🕒 <b>Active Window:</b> <code>{window_str}</code>\n"
        f"🌙 <b>Daily Check-In:</b> <code>{checkin_str}</code> (<code>{html.escape(tz_name)}</code>)\n"
        f"📭 <b>Empty-Day Alerts:</b> {html.escape(empty_str)}\n"
        f"🎉 <b>When 100% Done:</b> {html.escape(all_done_str)}\n"
        f"⏸️ <b>Snooze:</b> {snooze_str}\n"
        f"🔄 <b>Sheet Sync:</b> {two_way_str}\n"
        f"🆔 <b>Chat ID:</b> <code>{settings.chat_id}</code>"
    )


def format_help(checkin_time: str, tz_name: str) -> str:
    return (
        "📖 <b>Daily Chores Bot — Help</b>\n\n"
        "<b>Commands:</b>\n"
        "• /today — View &amp; tick today's chores from Google Sheets\n"
        "• /checkin — Open today's interactive check-in checklist\n"
        "• /day <code>DD.MM</code> — View or tick chores for a specific date (e.g. <code>/day 4.12</code>)\n"
        "• /stats — View your 7-day analytics &amp; streak\n"
        "• /sync — Force refresh from Google Sheets right now\n"
        "• /settings — Configure hourly window, check-in time &amp; snooze\n\n"
        f"<b>Schedule:</b>\n"
        f"• ⏰ Every hour on the hour — sends your remaining tasks for the day\n"
        f"• 🌙 Daily at <b>{html.escape(checkin_time)}</b> (<code>{html.escape(tz_name)}</code>) — "
        f"interactive checklist to tick everything you completed\n\n"
        "<b>Google Sheet Format:</b>\n"
        "Use columns <code>Day</code> (e.g. <code>16.12</code>), <code>Task / Activity</code>, "
        "<code>Category</code>, and <code>Done</code>."
    )
