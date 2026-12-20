"""Reminder timing rules (pure functions, easy to test).

* Every hour from REMIND_FROM (07:00) to REMIND_UNTIL (23:00) while tasks are open.
* From URGENT_FROM (12:00): every 30 minutes while less than URGENT_BELOW_PERCENT (50%) is done.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

GRACE = timedelta(minutes=20)  # still send a slot if the bot was down/busy at that exact minute


def in_window(now: datetime, cfg) -> bool:
    return cfg.day_start <= now.time().replace(second=0, microsecond=0) <= cfg.day_end


def progress(tasks) -> tuple[int, int]:
    return sum(1 for t in tasks if t.done), len(tasks)


def is_urgent(now: datetime, day: date, tasks, cfg) -> bool:
    done, total = progress(tasks)
    return (
        day == now.date()
        and total > 0
        and done < total
        and now.time() >= cfg.urgent_from
        and done * 100 < cfg.urgent_below * total
    )


def slots(day: date, tz, cfg, urgent: bool) -> list[datetime]:
    start = datetime.combine(day, cfg.day_start, tz)
    end = datetime.combine(day, cfg.day_end, tz)
    out = []
    t = start
    while t <= end:
        out.append(t)
        t += timedelta(hours=1)
    if urgent:
        t = datetime.combine(day, cfg.urgent_from, tz)
        while t <= end:
            out.append(t)
            t += timedelta(minutes=30)
    return sorted(set(out))


def due_slot(now: datetime, cfg, done: int, total: int) -> datetime | None:
    """Latest reminder slot that is due right now, or None."""
    if total == 0 or done >= total:
        return None
    urgent = done * 100 < cfg.urgent_below * total
    due = [s for s in slots(now.date(), now.tzinfo, cfg, urgent) if s <= now < s + GRACE]
    return max(due) if due else None
