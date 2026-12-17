"""HTML message formatters for premium Telegram UX."""

from __future__ import annotations

from collections import deque
import html
import random
from datetime import date, datetime
import math
from zoneinfo import ZoneInfo

from bot.models import ChoreTask, DaySummary, NewsArticle, NewsFeedResult, UserSettings
from bot.news import NEWS_CATEGORIES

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
    "🔥 Stop waiting for the right mood — attack one chore right now!",
    "⚡ Another hour is ticking. Zero excuses — finish a task before the next hour hits!",
    "⚔️ Discipline beats motivation every single day. Pick one task and crush it NOW.",
    "🚀 Your future isn't built tomorrow — it's built in this exact hour. Get moving!",
    "💣 Comfort steals your ambition. Do the hardest task on your list right now.",
    "🦁 Winners execute while everyone else makes excuses. Move that progress bar!",
    "⏳ An hour wasted never comes back. Lock in for 50 minutes and check one off!",
    "🎯 Unchecked tasks don't finish themselves. Stand up, focus, and execute!",
    "💎 Small daily wins create massive results. Prove how bad you want it this hour!",
    "🔨 Stop negotiating with procrastination. Start immediately — momentum follows action!",
    "⚡ Nobody is coming to do your work for you. Own this hour and deliver!",
    "🔥 Average people quit when they don't feel like it. Stay relentless and finish one!",
    "🏹 Focus is a superpower. Silence distractions and knock out your next task!",
    "💪 Pain of discipline weighs ounces; pain of regret weighs tons. Do the work now!",
    "🚀 Dreams without execution are just wishes. Turn one item below into a checkmark!",
    "⚡ Don't let this hour slip through your fingers. Attack your list with full intensity!",
    "⚔️ Every checked box makes you stronger. Refuse to end this hour at the same score!",
    "🔥 Action cures hesitation. Open your material right now and push through!",
    "🏆 Champions win the day one hour at a time. Make this hour count!",
    "💥 Excuses build nothing. Hard focus for the next 45 minutes — go!",
    "🧭 Keep the promise you made to yourself today. Finish the very next task!",
    "⚡ Momentum starts the second you begin. Five seconds — count down and start NOW!",
    "🔥 Do not carry today's work into tonight's regret. Crush a chore right this hour!",
    "🦁 Outwork yesterday's version of yourself. Check off at least one mission now!",
)

_rng = random.SystemRandom()
_recent_push_indices: deque[int] = deque(maxlen=10)


def pick_hourly_push_sentence() -> str:
    """Return a random short, hard-hitting push sentence without repeating recent hours."""
    candidates = [
        idx for idx in range(len(_HOURLY_PUSH_SENTENCES)) if idx not in _recent_push_indices
    ]
    if not candidates:
        _recent_push_indices.clear()
        candidates = list(range(len(_HOURLY_PUSH_SENTENCES)))
    chosen = _rng.choice(candidates)
    _recent_push_indices.append(chosen)
    return _HOURLY_PUSH_SENTENCES[chosen]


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


def _format_hourly_pending_line(idx: int, task: ChoreTask) -> str:
    icon = task_action_icon(task.title, task.category)
    safe_title = html.escape(task.title)
    cat_part = ""
    if task.category.strip():
        cat_icon = category_icon(task.category)
        cat_part = f"  <i>[{cat_icon} {html.escape(task.category.strip())}]</i>"
    return f"{idx}. {icon} <b>{safe_title}</b>{cat_part}"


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
        f"I'm your <b>Personal Productivity &amp; World News Assistant</b>.\n\n"
        f"📅 <b>Today:</b> {today_label}\n"
        f"🔗 <b>Sheet Status:</b> {sheet_status}\n"
        f"⏰ <b>Hourly Push:</b> 07:00 – 23:00 (<code>{html.escape(tz_name)}</code>)\n"
        f"🌙 <b>Evening Check-In:</b> Daily at <b>{html.escape(checkin_time)}</b>\n"
        f"📰 <b>World News:</b> Live global briefings inside Telegram\n"
        f"🆔 <b>Your Chat ID:</b> <code>{chat_id}</code>\n\n"
        f"{today_block}\n\n"
        f"Use the menu buttons below anytime to view today's tasks, check items off, "
        f"read international news, review stats, or tune your schedule."
    )


def format_hourly_briefing(
    summary: DaySummary,
    now: datetime,
    *,
    from_cache: bool = False,
    push_sentence: str | None = None,
) -> str:
    del now  # Greeting and date/time intentionally replaced by strong pushing sentence
    cache_note = "\n<i>⚠️ Offline cache (Google Sheet temporarily unavailable)</i>" if from_cache else ""

    if summary.total == 0:
        push_line = html.escape(push_sentence or pick_hourly_push_sentence())
        return (
            f"<b>{push_line}</b>{cache_note}\n\n"
            f"📭 <b>No chores found for {format_date_short(summary.task_date)}</b> in your Google Sheet.\n\n"
            f"<i>Write today's tasks in your sheet under Day <code>{format_date_short(summary.task_date)}</code> "
            f"and start executing!</i>"
        )

    pending_tasks = [t for t in summary.tasks if not t.done]
    done_tasks = [t for t in summary.tasks if t.done]

    if pending_tasks:
        top_banner = f"<b>{html.escape(push_sentence or pick_hourly_push_sentence())}</b>"
        bar_icon = "📊"
    else:
        top_banner = "🏆 <b>Relentless execution — every single mission for today is complete!</b>"
        bar_icon = "🏅"

    lines = [
        top_banner + cache_note,
        "",
        f"{bar_icon} {progress_bar(summary.completed, summary.total)}",
        "",
    ]

    if pending_tasks:
        lines.append(f"🔥 <b>Focus Missions ({len(pending_tasks)} remaining):</b>")
        for idx, task in enumerate(summary.tasks, start=1):
            if not task.done:
                lines.append(_format_hourly_pending_line(idx, task))
    else:
        lines.append("🎉 <b>All chores for today are done!</b>")

    if done_tasks and pending_tasks:
        lines.append("")
        lines.append(f"☑️ <b>Crushed Today ({len(done_tasks)}):</b>")
        for task in done_tasks:
            lines.append(f"• ✔️ <s>{html.escape(task.title)}</s>")

    lines.append("")
    if pending_tasks:
        lines.append("👇 <i>Tap <b>“✅ Tick / Check Off”</b> below the moment you finish one!</i>")
    else:
        lines.append("✨ <i>Elite consistency today — keep that standard high.</i>")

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
        "📖 <b>Productivity &amp; World News Bot — Help</b>\n\n"
        "<b>Commands:</b>\n"
        "• /today — View &amp; tick today's chores from Google Sheets\n"
        "• /checkin — Open today's interactive check-in checklist\n"
        "• /news — Open the international World News dashboard\n"
        "• /day <code>DD.MM</code> — View or tick chores for a specific date (e.g. <code>/day 4.12</code>)\n"
        "• /stats — View your 7-day analytics &amp; streak\n"
        "• /sync — Force refresh from Google Sheets right now\n"
        "• /settings — Configure hourly window, check-in time &amp; snooze\n\n"
        f"<b>Schedule:</b>\n"
        f"• ⏰ Every hour from <b>07:00</b> until end of day — sends remaining tasks with a push\n"
        f"• 🌙 Daily at <b>{html.escape(checkin_time)}</b> (<code>{html.escape(tz_name)}</code>) — "
        f"interactive checklist to tick everything you completed\n\n"
        "<b>Google Sheet Format:</b>\n"
        "Use columns <code>Day</code> (e.g. <code>16.12</code>), <code>Task / Activity</code>, "
        "<code>Category</code>, and <code>Done</code>."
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
        "📰 <b>WORLD NEWS DASHBOARD</b>\n"
        "━━━━━━━━━━━━━━\n\n"
        "Read verified international reporting from reputable global newsrooms "
        "directly inside Telegram — no browser redirects or clutter.\n\n"
        f"🌐 <b>Edition:</b> International ({html.escape(lang_display)})\n"
        f"🕒 <b>Timezone:</b> <code>{html.escape(tz_name)}</code>\n\n"
        "Choose a news desk below:"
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
    divider = "━━━━━━━━━━━━━━"

    header_block = f"📰 <b>WORLD NEWS</b>\n{divider}\n\n<b>{html.escape(header_title)}</b>"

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
        divider,
        "",
        f"<b>{html.escape(header_title)}</b>  •  <i>{' • '.join(meta_parts)}</i>",
    ]

    if feed.stale_cache and feed.error_kind == "rate_limit":
        lines.append("<i>ℹ️ Daily API limit reached — showing recently cached stories.</i>")
    elif feed.stale_cache:
        lines.append("<i>ℹ️ Live feed temporarily unreachable — showing cached stories.</i>")

    lines.append(divider)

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
                "",
                divider,
            ]
        )

    return "\n".join(lines), clamped_page, total_pages, page_items
