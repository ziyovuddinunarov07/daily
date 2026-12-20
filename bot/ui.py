"""Message text + inline keyboards.

Callback data (max 64 bytes):
  t|YYYYMMDD|row|key  toggle task      v|YYYYMMDD  show day card
  a|YYYYMMDD          open calendar    c|YYYYMM    calendar month
  p|YYYYMMDD          pick day         x           cancel add
  s|YYYYMMDD          snooze menu      z|min|YYYYMMDD  snooze (0 = resume)
  n                   no-op
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from html import escape

WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = calendar.month_name
MAX_MONTHS_AHEAD = 2


def dkey(d: date) -> str:
    return d.strftime("%Y%m%d")


def parse_dkey(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def short(text: str, n: int = 45) -> str:
    return text if len(text) <= n else text[: n - 1] + "\u2026"


def day_label(d: date) -> str:
    return f"{d.day:02d}.{d.month:02d} \u00b7 {WEEKDAYS[d.weekday()]}"


def card(day: date, tasks, *, snooze_until: datetime | None, urgent: bool, snooze_open: bool = False):
    total = len(tasks)
    done = sum(1 for t in tasks if t.done)
    if not total:
        head = f"\U0001f4ed <b>{day_label(day)}</b> \u00b7 no tasks"
    else:
        icon = "\u2705" if done == total else ("\U0001f534" if urgent else "\U0001f4cb")
        head = f"{icon} <b>{day_label(day)}</b> \u00b7 {done}/{total}"
    lines = [head]
    lines += [f"\u25ab\ufe0f {escape(t.title)}" for t in tasks if not t.done]
    if snooze_until:
        lines.append(f"\n\U0001f4a4 until {snooze_until:%H:%M}")
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\u2026"

    d = dkey(day)
    kb = [
        [btn(("\u2705 " if t.done else "\u2b1c ") + short(t.title), f"t|{d}|{t.row}|{t.key}")]
        for t in tasks
    ]
    if snooze_open:
        kb.append([btn(f"\U0001f4a4 {h}h", f"z|{h * 60}|{d}") for h in (1, 2, 4)])
        last = [btn("\U0001f514 Resume", f"z|0|{d}")] if snooze_until else []
        kb.append(last + [btn("\u2716", f"v|{d}")])
    else:
        zz = f"\U0001f4a4 {snooze_until:%H:%M}" if snooze_until else "\U0001f4a4"
        kb.append([
            btn("\u2039", f"v|{dkey(day - timedelta(days=1))}"),
            btn("\u2795", f"a|{d}"),
            btn(zz, f"s|{d}"),
            btn("\u203a", f"v|{dkey(day + timedelta(days=1))}"),
        ])
    return text, {"inline_keyboard": kb}


def calendar_view(year: int, month: int, today: date, pending_text: str | None = None):
    if pending_text:
        text = f"\u2795 <b>{escape(short(pending_text, 300))}</b>\nPick a day"
    else:
        text = "\u2795 <b>Pick a day</b>"
    kb = [
        [btn(f"{MONTHS[month]} {year}", "n")],
        [btn(w[:2], "n") for w in WEEKDAYS],
    ]
    for week in calendar.monthcalendar(year, month):
        row, any_day = [], False
        for d in week:
            day = date(year, month, d) if d else None
            if day and day >= today:
                any_day = True
                row.append(btn(f"\u2022{d}\u2022" if day == today else str(d), f"p|{dkey(day)}"))
            else:
                row.append(btn("\u00b7", "n"))
        if any_day:
            kb.append(row)
    months_ahead = (year - today.year) * 12 + month - today.month
    prev_m = date(year, month, 1) - timedelta(days=1)
    next_m = date(year, month, 28) + timedelta(days=4)
    nav = [btn("\u2039", f"c|{prev_m:%Y%m}")] if months_ahead > 0 else []
    nav.append(btn("\u2716", "x"))
    if months_ahead < MAX_MONTHS_AHEAD:
        nav.append(btn("\u203a", f"c|{next_m:%Y%m}"))
    kb.append(nav)
    return text, {"inline_keyboard": kb}


def prompt_view(day: date):
    text = f"\u270f\ufe0f <b>{day_label(day)}</b>\nSend the task (one per line for several)"
    kb = [[btn("\u2039 Days", f"a|{dkey(day)}"), btn("\u2716", f"v|{dkey(day)}")]]
    return text, {"inline_keyboard": kb}
