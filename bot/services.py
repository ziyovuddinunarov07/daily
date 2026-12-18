"""High-level synchronization, 2-way Google Sheet write-back, and chore creation services."""

from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from bot.config import BASE_DIR, persist_env_var
from bot.models import ChoreTask, SyncResult
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)

_LEADING_BULLET_RE = re.compile(
    r"^(?:[-*•▪‣➕🔸🟢⚪🔹]|\d+[.)])\s*(?:\[[xX✓✔✅ ]\]\s*)?"
)
_TRAILING_HASHTAG_RE = re.compile(r"^(.*\S)\s+#([A-Za-z0-9_/-]{2,24})$")


def parse_chore_input_lines(raw_text: str) -> list[tuple[str, str]]:
    """Parse one or multiple lines of user chore text into [(title, category), ...]."""
    items: list[tuple[str, str]] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = _LEADING_BULLET_RE.sub("", line).strip()
        if not line:
            continue

        category = ""
        if "|" in line:
            left, right = line.rsplit("|", 1)
            if left.strip():
                line = left.strip()
                category = right.strip()
        elif m := _TRAILING_HASHTAG_RE.match(line):
            line = m.group(1).strip()
            category = m.group(2).strip()

        if line:
            items.append((line, category))
    return items


async def flush_pending_to_sheet(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    target_date: date | None = None,
) -> int:
    """Push any unsynced local Telegram chores and pending checkbox ticks to Google Sheets."""
    if not getattr(sheets, "has_writeback", False):
        return 0

    synced_count = 0
    unsynced_local = storage.list_unsynced_local_tasks(chat_id, target_date)
    if unsynced_local and hasattr(sheets, "push_add_tasks"):
        by_date: dict[date, list[ChoreTask]] = {}
        for task in unsynced_local:
            by_date.setdefault(task.task_date, []).append(task)

        for day, day_tasks in by_date.items():
            rows = await sheets.push_add_tasks(
                task_date=day,
                items=[(t.title, t.category) for t in day_tasks],
            )
            if rows and len(rows) == len(day_tasks):
                for task, row_num in zip(day_tasks, rows):
                    if row_num > 0:
                        storage.mark_task_sheet_synced(
                            chat_id, task.id, done=False, sheet_row=row_num
                        )
                        synced_count += 1
                        if task.done:
                            ok = await sheets.push_task_done(
                                row_number=row_num,
                                task_date=task.task_date,
                                title=task.title,
                                done=True,
                            )
                            if ok:
                                storage.mark_task_sheet_synced(
                                    chat_id, task.id, done=True, sheet_row=row_num
                                )

    pending_ticks = storage.list_pending_tick_sync_tasks(chat_id, target_date)
    for task in pending_ticks:
        ok = await sheets.push_task_done(
            row_number=task.sheet_row,
            task_date=task.task_date,
            title=task.title,
            done=task.done,
        )
        if ok:
            storage.mark_task_sheet_synced(chat_id, task.id, done=task.done)
            synced_count += 1

    return synced_count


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
        if getattr(sheets, "has_writeback", False):
            await flush_pending_to_sheet(sheets, storage, chat_id, target_date)
        all_tasks = await sheets.fetch_all_tasks(target_date, force=force)
        tasks = storage.sync_day_tasks(chat_id, target_date, all_tasks)
        if getattr(sheets, "has_writeback", False):
            flushed = await flush_pending_to_sheet(sheets, storage, chat_id, target_date)
            if flushed > 0:
                tasks = storage.get_day_tasks(chat_id, target_date)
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
        if getattr(sheets, "has_writeback", False):
            await flush_pending_to_sheet(sheets, storage, chat_id)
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
    """Toggle a task locally and immediately push 2-way checkbox update to Google Sheets."""
    updated = storage.toggle_task(chat_id, task_id)
    if updated is None:
        return None

    # If this task was added locally before write-back was active, create its sheet row first
    if updated.sheet_row == 0 and getattr(sheets, "has_writeback", False) and hasattr(
        sheets, "push_add_tasks"
    ):
        created_rows = await sheets.push_add_tasks(
            task_date=updated.task_date,
            items=[(updated.title, updated.category)],
        )
        if created_rows and created_rows[0] > 0:
            storage.mark_task_sheet_synced(
                chat_id, updated.id, done=False, sheet_row=created_rows[0]
            )
            updated = storage.get_task(chat_id, task_id) or updated

    wrote = await sheets.push_task_done(
        row_number=updated.sheet_row,
        task_date=updated.task_date,
        title=updated.title,
        done=updated.done,
    )
    if wrote:
        storage.mark_task_sheet_synced(chat_id, updated.id, done=updated.done)
        updated = storage.get_task(chat_id, task_id) or updated
    return updated


async def set_all_done_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_date: date,
    *,
    done: bool,
) -> list[ChoreTask]:
    """Mark all tasks for a date done/undone and sync checkboxes back to Google Sheets."""
    if getattr(sheets, "has_writeback", False):
        await flush_pending_to_sheet(sheets, storage, chat_id, task_date)

    tasks = storage.set_all_tasks_done(chat_id, task_date, done=done)
    if not tasks:
        return tasks

    if hasattr(sheets, "push_set_all_done"):
        wrote = await sheets.push_set_all_done(
            task_date=task_date,
            tasks=[(t.sheet_row, t.title) for t in tasks if t.sheet_row > 0],
            done=done,
        )
        if wrote:
            storage.mark_day_tasks_sheet_synced(chat_id, task_date, done=done)
            return storage.get_day_tasks(chat_id, task_date)
    else:
        all_ok = True
        for task in tasks:
            ok = await sheets.push_task_done(
                row_number=task.sheet_row,
                task_date=task.task_date,
                title=task.title,
                done=task.done,
            )
            if ok:
                storage.mark_task_sheet_synced(chat_id, task.id, done=task.done)
            else:
                all_ok = False
        if all_ok:
            return storage.get_day_tasks(chat_id, task_date)

    return tasks


async def add_chores_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    target_date: date,
    items: list[tuple[str, str]],
) -> tuple[list[ChoreTask], bool]:
    """Add one or more chores for target_date in SQLite and write them to Google Sheets."""
    cleaned = [(t.strip(), c.strip()) for t, c in items if t.strip()]
    if not cleaned:
        return [], False

    assigned_rows: list[int] | None = None
    if getattr(sheets, "has_writeback", False) and hasattr(sheets, "push_add_tasks"):
        assigned_rows = await sheets.push_add_tasks(task_date=target_date, items=cleaned)

    synced_to_sheet = bool(assigned_rows and len(assigned_rows) == len(cleaned))
    created_tasks: list[ChoreTask] = []
    for idx, (title, category) in enumerate(cleaned):
        row_num = assigned_rows[idx] if (synced_to_sheet and assigned_rows) else 0
        task = storage.add_task(
            chat_id,
            target_date,
            title,
            category,
            sheet_row=max(0, row_num),
        )
        created_tasks.append(task)

    return created_tasks, synced_to_sheet


async def connect_writeback_url(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    url: str,
    secret: str | None = None,
) -> tuple[bool, str, int]:
    """Validate and persist a Google Apps Script Web App URL, then flush pending tasks."""
    cleaned_url = url.strip()
    prev_url = getattr(sheets, "apps_script_url", None)
    prev_secret = getattr(sheets, "apps_script_secret", None)

    sheets.configure_writeback(cleaned_url, secret)
    ok, info = await sheets.ping_writeback()
    if not ok:
        sheets.configure_writeback(prev_url, prev_secret)
        return False, info, 0

    storage.set_app_setting("apps_script_url", cleaned_url)
    is_workspace_db = storage.db_path.resolve().is_relative_to(BASE_DIR.resolve())
    if is_workspace_db:
        persist_env_var("GOOGLE_APPS_SCRIPT_URL", cleaned_url)
    if secret is not None:
        storage.set_app_setting("apps_script_secret", secret.strip())
        if is_workspace_db:
            persist_env_var("GOOGLE_APPS_SCRIPT_SECRET", secret.strip())

    flushed = await flush_pending_to_sheet(sheets, storage, chat_id)
    return True, info, flushed
