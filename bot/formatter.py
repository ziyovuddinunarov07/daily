"""HTML message formatters for premium Telegram UX."""

from __future__ import annotations

from datetime import date, datetime
import html
import math
import random
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from bot.models import ChoreTask, DaySummary, NewsArticle, NewsFeedResult, UserSettings
from bot.news import NEWS_CATEGORIES

if TYPE_CHECKING:
    from bot.storage import Storage

ICON_DONE = "🟢"
ICON_PENDING = "🔸"

_CATEGORY_ICONS = {
    "learning": "📚",
    "study": "📚",
    "education": "🎓",
    "mba": "🎓",
    "health": "💪",
    "fitness": "🏃",
    "sport": "🏃",
    "work": "💼",
    "business": "🚀",
    "finance": "💰",
    "money": "💰",
    "econ": "📈",
    "stat": "📐",
    "math": "📐",
    "personal": "🌿",
    "reading": "📖",
    "home": "🏠",
    "content": "🎬",
    "tech": "💻",
    "code": "💻",
    "strategy": "🧭",
    "plan": "🧭",
}

_TASK_TITLE_ICONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("typing", "keyboard", "type"), "⌨️"),
    (("listen", "podcast", "audiobook", "audio"), "🎧"),
    (("watch", "video", "lesson", "lecture", "course", "p9"), "🎬"),
    (("read", "book", "page", "chapter", "mba"), "📖"),
    (("meet", "meeting", "teacher", "call", "interview", "mentor"), "🤝"),
    (("strateg", "plan", "plane", "goal", "roadmap"), "🧭"),
    (("stat", "math", "econ", "microecon", "macroecon", "mustakil", "mustaqil", "ish"), "📐"),
    (("money", "finance", "budget", "invest"), "💰"),
    (("gym", "workout", "run", "exercise", "train", "pushup"), "💪"),
    (("write", "essay", "notes", "journal", "report"), "✍️"),
    (("code", "coding", "python", "project", "build", "bot"), "💻"),
    (("clean", "room", "laundry", "shop", "buy"), "🏡"),
)

_HOURLY_PUSH_SENTENCES: tuple[str, ...] = (
    "⚡ Stop wasting time. Start working.",
    "🔥 Your goals will not achieve themselves. Move!",
    "🎯 Less thinking. More execution.",
    "⏳ Another hour is gone. What have you accomplished?",
    "🚀 Get up. Get focused. Finish the task.",
    "💪 Discipline matters more than motivation.",
    "⚠️ Stop making excuses. Complete your responsibilities.",
    "🔥 Nobody is coming to do your work for you.",
    "🎯 Your future depends on what you do right now.",
    "⏰ You said you would do it. Prove it.",
    "💥 Enough planning. Start executing.",
    "⚡ Every unfinished task is a promise you broke to yourself.",
    "🚀 Work now. Enjoy the results later.",
    "🔥 Don't let another hour disappear without progress.",
    "🎯 Your competition is working while you are hesitating.",
    "⚠️ You have responsibilities. Take them seriously.",
    "💪 Finish what you started.",
    "⏳ Time is passing whether you work or not.",
    "🔥 Actions, not excuses. Get moving.",
    "🚀 Make this hour count.",
    "⚡ Close the distractions. Open the work. Execute.",
    "🔥 Procrastination steals your ambition one hour at a time.",
    "🎯 Results only respect completed tasks. Do one now.",
    "⏳ Comfort right now becomes regret tonight. Get moving.",
    "💪 Self-respect is earned by doing what you promised.",
    "⚠️ Delaying the work does not make it easier. Start now.",
    "🚀 Momentum begins the second you take action.",
    "💥 Stop negotiating with laziness. Attack your list.",
    "⚡ You know exactly what needs to be done. Do it.",
    "🔥 Average effort produces average results. Raise your standard.",
    "🎯 Focus for the next fifty minutes and finish a task.",
    "⏰ Another hour on the clock. Show real progress.",
    "💪 Mood is irrelevant. Execute the plan.",
    "🚀 Do the hardest task on your list first.",
    "⚠️ Unfinished work does not disappear. Handle it now.",
    "🔥 Lock in right now and move that progress bar.",
    "⏳ Wasted hours never come back. Use this one well.",
    "🎯 Talking about goals changes nothing. Execution changes everything.",
    "⚡ Silence your phone, sit down, and finish the next item.",
    "💥 Zero hesitation. Pick a task and complete it.",
    "💪 Discipline is doing the work when you least feel like it.",
    "🔥 Refuse to end this hour at the exact same score.",
    "🚀 Build your future with what you finish in this hour.",
    "⚠️ Excuses sound convincing only to the person making them.",
    "🎯 Keep your word to yourself. Check off a task.",
    "⏰ The clock is moving. Match it with real output.",
    "⚡ Hard focus now saves you from stress tonight.",
    "🔥 Stop waiting for the perfect moment. Start immediately.",
    "💪 Winners execute daily, especially on ordinary days.",
    "🚀 Turn intention into a green checkmark right now.",
    "⏳ Don't carry morning tasks into midnight regret.",
    "💥 One focused hour beats a whole day of distractions.",
    "🎯 Your standards are defined by what you actually finish.",
    "⚠️ Step up and clear the next responsibility on your list.",
    "⚡ Energy follows action. Begin the work now.",
    "🔥 Be stricter with yourself than anyone else could be.",
    "💪 Consistency is built one completed task at a time.",
    "🚀 Stop scrolling. Start producing.",
    "⏰ You wrote this list for a reason. Honor it.",
    "💥 Outwork yesterday's version of yourself this hour.",
    "🎯 Precision, focus, execution. Get it done.",
    "⚡ No shortcuts, no delays. Do the work.",
    "🔥 Prove your discipline before the next hour arrives.",
    "💪 Own your schedule or procrastination will own you.",
)

ACCOUNTABILITY_SENTENCES = _HOURLY_PUSH_SENTENCES

_rng = random.SystemRandom()
_memory_used_by_day: dict[tuple[int, date], set[int]] = {}
_memory_last_idx: dict[int, int] = {}


def reset_in_memory_push_history() -> None:
    """Clear in-memory fallback history (used in unit tests)."""
    _memory_used_by_day.clear()
    _memory_last_idx.clear()


def pick_hourly_push_sentence(
    *,
    chat_id: int | None = None,
    task_date: date | None = None,
    storage: Storage | None = None,
) -> str:
    """Select a random tough-love accountability sentence without consecutive or same-day repeats."""
    total_pool = len(_HOURLY_PUSH_SENTENCES)
    target_day = task_date or date.today()
    uid = chat_id if chat_id is not None else 0

    if storage is not None and chat_id is not None:
        used_today, last_idx = storage.get_accountability_history(chat_id, target_day)
        excluded = set(used_today)
        if last_idx is not None:
            excluded.add(last_idx)
        candidates = [idx for idx in range(total_pool) if idx not in excluded]
        if not candidates:
            storage.clear_day_accountability_history(chat_id, target_day)
            candidates = [idx for idx in range(total_pool) if idx != last_idx] or list(
                range(total_pool)
            )
        chosen = _rng.choice(candidates)
        storage.record_accountability_sentence(chat_id, target_day, chosen)
        return _HOURLY_PUSH_SENTENCES[chosen]

    # Prune stale in-memory days for this user so history resets automatically each new day
    for key in [k for k in _memory_used_by_day if k[0] == uid and k[1] != target_day]:
        _memory_used_by_day.pop(key, None)

    used_set = _memory_used_by_day.setdefault((uid, target_day), set())
    last_idx = _memory_last_idx.get(uid)
    excluded = set(used_set)
    if last_idx is not None:
        excluded.add(last_idx)

    candidates = [idx for idx in range(total_pool) if idx not in excluded]
    if not candidates:
        used_set.clear()
        candidates = [idx for idx in range(total_pool) if idx != last_idx] or list(
            range(total_pool)
        )

    chosen = _rng.choice(candidates)
    used_set.add(chosen)
    _memory_last_idx[uid] = chosen
    return _HOURLY_PUSH_SENTENCES[chosen]


def extract_hourly_push_sentence(rendered_text: str | None) -> str | None:
    """Extract the existing accountability sentence from a rendered hourly message during in-place edits."""
    if not rendered_text:
        return None
    lines = [ln.strip() for ln in rendered_text.splitlines() if ln.strip()]
    if not lines:
        return None
    if lines[0].startswith("━━━━"):
        if len(lines) < 2:
            return None
        candidate = lines[1]
    else:
        candidate = lines[0]
    if candidate.startswith(("🏆 ALL TASKS COMPLETED", "📊 DAILY PROGRESS", "📭 No chores")):
        return None
    return candidate


def category_icon(category: str) -> str:
    cleaned = category.strip().lower()
    for key, icon in _CATEGORY_ICONS.items():
        if key in cleaned:
            return icon
    return "🏷️"


def task_action_icon(title: str, category: str = "") -> str:
    """Pick the best visual icon for a pending task based on its activity or category."""
    lowered = title.strip().lower()
    for keywords, icon in _TASK_TITLE_ICONS:
        if any(kw in lowered for kw in keywords):
            return icon
    if category.strip():
        cat_ic = category_icon(category)
        if cat_ic != "🏷️":
            return cat_ic
    return "🔹"


def progress_bar(completed: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "▫️" * width + " 0%"
    ratio = max(0.0, min(1.0, completed / total))
    filled = round(ratio * width)
    percent = round(ratio * 100)
    bar = "🟩" * filled + "▫️" * (width - filled)
    return f"{bar} <b>{percent}%</b> ({completed}/{total})"


def format_date_long(d: date) -> str:
    return d.strftime("%A, %d %B %Y")


def format_date_short(d: date) -> str:
    return f"{d.day}.{d.month:02d}"


def format_date_ddmm(d: date) -> str:
    return f"{d.day:02d}.{d.month:02d}"


def _format_task_line(idx: int, task: ChoreTask, *, strike_done: bool = True) -> str:
    icon = ICON_DONE if task.done else ICON_PENDING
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


def hourly_progress_squares(completed: int, total: int, width: int = 10) -> str:
    """Render the 10-block progress bar for hourly accountability notifications."""
    if total <= 0:
        return "▫️" * width
    ratio = max(0.0, min(1.0, completed / total))
    filled = round(ratio * width)
    return "🟩" * filled + "▫️" * (width - filled)


def _format_hourly_task_line(idx: int, task: ChoreTask) -> str:
    icon = ICON_DONE if task.done else ICON_PENDING
    safe_title = html.escape(task.title)
    title_part = safe_title if task.done else f"<b>{safe_title}</b>"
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
    two_way_enabled: bool = False,
) -> str:
    name = html.escape(first_name or "there")
    today_label = format_date_long(summary.task_date)
    if from_cache:
        sheet_status = "⚠️ Offline cache"
    elif two_way_enabled:
        sheet_status = "🟢 2-Way Live Sync"
    else:
        sheet_status = "🟡 Connected (link 2-way in ⚙️ Settings)"

    if summary.total == 0:
        today_block = f"📭 No chores for <b>{format_date_short(summary.task_date)}</b> yet."
    else:
        today_block = (
            f"📋 <b>Today:</b> {summary.completed}/{summary.total}\n"
            f"{progress_bar(summary.completed, summary.total)}"
        )

    return (
        f"✨ <b>Welcome, {name}!</b>\n\n"
        f"📅 <b>{today_label}</b>\n"
        f"🔗 <b>Sheet:</b> {sheet_status}\n"
        f"⏰ <b>Push:</b> 07:00–23:00 • 🌙 <b>{html.escape(checkin_time)}</b> (<code>{html.escape(tz_name)}</code>)\n"
        f"🆔 <b>ID:</b> <code>{chat_id}</code>\n\n"
        f"{today_block}"
    )


def format_hourly_briefing(
    summary: DaySummary,
    now: datetime | None = None,
    *,
    from_cache: bool = False,
    push_sentence: str | None = None,
    chat_id: int | None = None,
    storage: Storage | None = None,
) -> str:
    """Format the hourly accountability notification (no manual date, time, or 'Good Morning' header)."""
    del now  # Manual date/time and 'Good Morning — Hourly Focus' intentionally excluded
    cache_note = "\n\n<i>⚠️ Offline cache</i>" if from_cache else ""

    if summary.total == 0:
        chosen = push_sentence or pick_hourly_push_sentence(
            chat_id=chat_id,
            task_date=summary.task_date,
            storage=storage,
        )
        return (
            f"<b>{html.escape(chosen)}</b>\n\n"
            f"📭 <b>No chores have been added for today yet.</b>"
            f"{cache_note}"
        )

    bar = hourly_progress_squares(summary.completed, summary.total)
    pct_line = f"<b>{summary.percent}% COMPLETED ({summary.completed}/{summary.total})</b>"
    task_lines = [
        _format_hourly_task_line(idx, task) for idx, task in enumerate(summary.tasks, start=1)
    ]

    if summary.pending == 0:
        lines = [
            "🏆 <b>ALL TASKS COMPLETED!</b>",
            "",
            "🔥 <b>Excellent work! You kept your promises to yourself.</b>" + cache_note,
            "",
            "📊 <b>DAILY PROGRESS</b>",
            "",
            bar,
            "",
            pct_line,
            "",
            "🎯 <b>YOUR TASKS — 0 REMAINING</b>",
            "",
            *task_lines,
        ]
        return "\n".join(lines)

    chosen = push_sentence or pick_hourly_push_sentence(
        chat_id=chat_id,
        task_date=summary.task_date,
        storage=storage,
    )
    lines = [
        f"<b>{html.escape(chosen)}</b>" + cache_note,
        "",
        "📊 <b>DAILY PROGRESS</b>",
        "",
        bar,
        "",
        pct_line,
        "",
        f"🎯 <b>YOUR TASKS — {summary.pending} REMAINING</b>",
        "",
        *task_lines,
        "",
        "💪 <b>Complete your tasks. No excuses.</b>",
    ]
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
        header = f"🌙 <b>Daily Check-In — {date_long}</b>{cache_note}"
    else:
        header = f"📋 <b>{date_long}</b>{cache_note}"

    if summary.total == 0:
        return (
            f"{header}\n\n"
            f"📭 <b>No chores for <code>{format_date_short(summary.task_date)}</code>.</b>"
        )

    lines = [
        header,
        "",
        progress_bar(summary.completed, summary.total),
        "",
    ]
    for idx, task in enumerate(summary.tasks, start=1):
        lines.append(_format_task_line(idx, task, strike_done=True))

    return "\n".join(lines)


def format_add_date_picker_prompt(
    today: date,
    month_start: date | None = None,
) -> str:
    if month_start is not None and (month_start.year, month_start.month) != (
        today.year,
        today.month,
    ):
        return (
            f"➕ <b>Add Chore — {month_start.strftime('%B %Y')}</b>\n\n"
            f"Select a day to add a chore:"
        )
    return "➕ <b>Add Chore</b>\n\nSelect a day to add a chore:"


def format_add_chore_prompt(target_date: date, today: date | None = None) -> str:
    del today
    return (
        f"➕ <b>Add Chore — {format_date_ddmm(target_date)}</b>\n\n"
        f"Type chore below <i>(send multiple lines to add several)</i>:"
    )


def format_sheet_connect_guide(
    sheet_url: str,
    *,
    is_connected: bool,
    service_account_email: str | None = None,
) -> str:
    badge = "🟢 Active" if is_connected else "🟡 Not linked yet"
    if service_account_email:
        return (
            f"🔗 <b>2-Way Google Sheet Sync</b> ({badge})\n\n"
            f"• <b>Mode:</b> Google Sheets API v4 (Service Account)\n"
            f"• <b>Service Account:</b> <code>{html.escape(service_account_email)}</code>\n"
            f"• Ensure this email has <b>Editor</b> access on your "
            f"<a href=\"{html.escape(sheet_url)}\">Google Sheet</a>."
        )
    return (
        f"🔗 <b>2-Way Google Sheet Sync</b> ({badge})\n\n"
        f"<b>Option A — Google Service Account (Recommended on Render):</b>\n"
        f"1. Set <code>GOOGLE_SERVICE_ACCOUNT_JSON</code> (and <code>GOOGLE_SHEET_GID=1001</code>) in environment variables.\n"
        f"2. Share your <a href=\"{html.escape(sheet_url)}\">Google Sheet</a> with the service account email as <b>Editor</b>.\n\n"
        f"<b>Option B — Google Apps Script Web App:</b>\n"
        f"1. Open <b>Extensions → Apps Script</b>, paste <code>apps_script/Code.gs</code>, and deploy as Web App (<i>Execute as: Me</i>, <i>Who has access: Anyone</i>).\n"
        f"2. Run <code>/connect https://script.google.com/macros/s/.../exec</code> here (and set <code>GOOGLE_APPS_SCRIPT_URL</code> in Render → Environment so it persists across restarts)."
    )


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
        f"{ICON_DONE} <b>All-Time Tracked:</b> {total_done}/{total_tasks} tasks (<b>{overall_pct}%</b>)",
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
    window_str = f"{settings.active_start_hour:02d}:00 – {settings.active_end_hour:02d}:00"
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

    two_way_str = "🟢 Active (2-Way Google Sheets)" if two_way_enabled else "🟡 Read-only (configure Service Account or Apps Script)"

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
        "📖 <b>Quick Reference</b>\n\n"
        "• /today — Today's chores\n"
        "• /add <code>chore</code> — Add a chore (or tap <b>➕ Add Chore</b>)\n"
        "• /checkin — Evening check-in\n"
        "• /day <code>DD.MM</code> — Chores for a specific date\n"
        "• /news — World News dashboard\n"
        "• /stats — 7-day analytics &amp; streak\n"
        "• /sync — Refresh from Google Sheet\n"
        "• /connect <code>url</code> — Link 2-way Google Sheet Web App\n"
        "• /settings — Schedule, snooze &amp; sync settings\n\n"
        f"⏰ <b>Hourly Push:</b> 07:00–23:00 • 🌙 <b>Check-In:</b> {html.escape(checkin_time)} (<code>{html.escape(tz_name)}</code>)"
    )


def _format_tz_timestamp(dt: datetime, tz: ZoneInfo) -> str:
    local_dt = dt.astimezone(tz)
    offset = local_dt.utcoffset()
    if offset is not None:
        total_minutes = int(offset.total_seconds() // 60)
        sign = "+" if total_minutes >= 0 else "-"
        abs_min = abs(total_minutes)
        hours, mins = divmod(abs_min, 60)
        tz_badge = f"UTC{sign}{hours}" if mins == 0 else f"UTC{sign}{hours}:{mins:02d}"
    else:
        tz_badge = "UTC"
    return f"{local_dt.strftime('%d %b %Y, %H:%M')} ({tz_badge})"


def format_news_dashboard(*, tz_name: str, language: str) -> str:
    lang_labels = {"en": "English", "ru": "Русский", "uz": "O'zbek"}
    lang_display = lang_labels.get(language.lower(), language.upper())
    return (
        "📰 <b>WORLD NEWS DASHBOARD</b>\n\n"
        f"🌐 <b>Edition:</b> International ({html.escape(lang_display)})\n"
        f"🕒 <b>Timezone:</b> <code>{html.escape(tz_name)}</code>"
    )


def format_news_feed(
    feed: NewsFeedResult,
    *,
    page: int,
    per_page: int,
    tz: ZoneInfo,
    tz_name: str,
) -> tuple[str, int, int, list[NewsArticle]]:
    """Format a paginated News category screen. Returns (html_text, clamped_page, total_pages, page_articles)."""
    spec = NEWS_CATEGORIES.get(feed.category_key)
    header_title = spec.header_title if spec else "🌍 WORLD NEWS"

    header_block = f"📰 <b>WORLD NEWS</b>\n\n<b>{html.escape(header_title)}</b>"

    if not feed.articles:
        if feed.error_kind == "missing_key":
            body = (
                "🔑 <b>News API Key Required</b>\n\n"
                "To activate live international news, add your free World News API key "
                "to your environment configuration:\n"
                "<code>NEWS_API_KEY=your_api_key</code>\n\n"
                "After saving <code>.env</code> and restarting the bot, tap <b>🔄 Refresh News</b> below."
            )
        elif feed.error_kind == "invalid_key":
            body = (
                "⚠️ <b>News API Authentication Error</b>\n\n"
                "Your configured <code>NEWS_API_KEY</code> was rejected by the provider. "
                "Please double-check the key in <code>.env</code>, restart, and tap <b>🔄 Refresh News</b>."
            )
        elif feed.error_kind == "rate_limit":
            body = (
                "⏳ <b>API Quota Reached</b>\n\n"
                "The daily news API request allowance has been reached for today. "
                "Please try again after the quota resets (00:00 UTC)."
            )
        elif feed.error_kind == "api_error":
            safe_reason = html.escape(
                feed.error_message or "The news service is temporarily unavailable."
            )
            body = (
                "⚠️ <b>News Service Temporarily Unavailable</b>\n\n"
                f"{safe_reason}\n\n"
                "Tap <b>🔄 Refresh News</b> below to try again."
            )
        else:
            body = "📭 No news is available right now. Please try again later."

        return f"{header_block}\n\n{body}", 1, 1, []

    safe_per_page = max(1, per_page)
    total_pages = max(1, math.ceil(len(feed.articles) / safe_per_page))
    clamped_page = max(1, min(page, total_pages))
    start_idx = (clamped_page - 1) * safe_per_page
    page_items = feed.articles[start_idx : start_idx + safe_per_page]

    meta_parts = [f"Page {clamped_page}/{total_pages}"]
    meta_parts.append(html.escape(tz_name))
    lines: list[str] = [
        "📰 <b>WORLD NEWS</b>",
        "",
        f"<b>{html.escape(header_title)}</b>  •  <i>{' • '.join(meta_parts)}</i>",
    ]

    if feed.stale_cache and feed.error_kind == "rate_limit":
        lines.append("<i>ℹ️ Daily API limit reached — showing recently cached stories.</i>")
    elif feed.stale_cache:
        lines.append("<i>ℹ️ Live feed temporarily unreachable — showing cached stories.</i>")

    # Budget summary length dynamically so 5 articles always stay well below Telegram's 4096-char limit
    summary_budget = 460 if safe_per_page <= 5 else max(240, 2200 // safe_per_page)

    for offset, article in enumerate(page_items, start=start_idx + 1):
        headline = html.escape(article.title.strip())
        cat_text = html.escape(article.category_label)
        pub_str = html.escape(_format_tz_timestamp(article.published_at, tz))
        source_text = html.escape(article.source)

        raw_sum = article.summary.strip()
        if len(raw_sum) > summary_budget:
            clipped = raw_sum[:summary_budget].rsplit(" ", 1)[0].rstrip(".,;:")
            raw_sum = clipped + "."
        summary_text = html.escape(raw_sum)

        lines.extend(
            [
                "",
                f"{offset}. 📰 <b>{headline}</b>",
                f"🌍 <b>Category:</b> {cat_text}",
                f"📅 <b>Published:</b> {pub_str}",
                f"📰 <b>Source:</b> {source_text}",
                f"📝 <b>Summary:</b>\n{summary_text}",
            ]
        )

    return "\n".join(lines), clamped_page, total_pages, page_items
