"""High-level synchronization and task-mutation services."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from bot.models import ChoreTask, SyncResult
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)


async def sync_user_day(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    target_date: date,
    *,
    force: bool = False,
) -> SyncResult:
    """Sync a single date from Google Sheets into SQLite, falling back to cache on error."""
    try:
        all_tasks = await sheets.fetch_all_tasks(target_date, force=force)
        tasks = storage.sync_day_tasks(chat_id, target_date, all_tasks)
        return SyncResult(tasks=tasks, from_cache=False, fetched_rows=len(all_tasks))
    except Exception as exc:
        logger.warning("Falling back to cached tasks for %s on %s: %s", chat_id, target_date, exc)
        cached = storage.get_day_tasks(chat_id, target_date)
        return SyncResult(tasks=cached, from_cache=True, error=str(exc))


async def sync_user_recent_history(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    end_date: date,
    *,
    days: int = 31,
    force: bool = False,
) -> tuple[bool, str | None]:
    """Sync all dates present in the sheet (up to trailing N days) for rich stats."""
    try:
        all_tasks = await sheets.fetch_all_tasks(end_date, force=force)
        start_date = end_date - timedelta(days=days - 1)
        dates_in_sheet = sorted(
            {t.task_date for t in all_tasks if start_date <= t.task_date <= end_date}
        )
        for day in dates_in_sheet:
            storage.sync_day_tasks(chat_id, day, all_tasks)
        return True, None
    except Exception as exc:
        logger.warning("Failed to sync recent history for %s: %s", chat_id, exc)
        return False, str(exc)


async def toggle_task_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_id: int,
) -> ChoreTask | None:
    """Toggle a task locally and push optional 2-way update to Google Sheets."""
    updated = storage.toggle_task(chat_id, task_id)
    if updated is not None:
        await sheets.push_task_done(
            row_number=updated.sheet_row,
            task_date=updated.task_date,
            title=updated.title,
            done=updated.done,
        )
    return updated


async def set_all_done_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_date: date,
    *,
    done: bool,
) -> list[ChoreTask]:
    """Mark all tasks for a date done/undone and optionally sync back to Google Sheets."""
    tasks = storage.set_all_tasks_done(chat_id, task_date, done=done)
    for task in tasks:
        await sheets.push_task_done(
            row_number=task.sheet_row,
            task_date=task.task_date,
            title=task.title,
            done=task.done,
        )
    return tasks
