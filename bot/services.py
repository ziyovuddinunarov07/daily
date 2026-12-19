"""High-level synchronization, strict 2-way Google Sheet write-back, and chore creation services."""

from __future__ import annotations

import logging
import os
import re
from datetime import date, timedelta
from urllib.parse import quote

import httpx

from bot.config import (
    BASE_DIR,
    is_render_environment,
    persist_env_var,
    validate_apps_script_url,
)
from bot.models import ChoreTask, SyncResult
from bot.sheets import GoogleSheetClient
from bot.storage import Storage

logger = logging.getLogger(__name__)

_RENDER_API_BASE = "https://api.render.com/v1"

_LEADING_BULLET_RE = re.compile(
    r"^(?:[-*•▪‣➕🔸🔶🟢⚪🔹]|\d+[.)])\s*(?:\[[xX✓✔✅ ]\]\s*)?"
)
_TRAILING_HASHTAG_RE = re.compile(r"^(.*\S)\s+#([A-Za-z0-9_/-]{2,24})$")


def parse_chore_input_lines(raw_text: str) -> list[tuple[str, str]]:
    """Parse one or multiple lines of user chore text into [(title, category), ...], ignoring blank lines."""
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
    *,
    include_ticks: bool = True,
) -> int:
    """Push any unsynced local Telegram chores (and optional pending ticks) to Google Sheets."""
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

    if include_ticks:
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
    authoritative: bool | None = None,
) -> SyncResult:
    """Sync a single date from Google Sheets into SQLite, using fresh Column A-C values as source of truth."""
    try:
        has_wb = bool(getattr(sheets, "has_writeback", False))
        if has_wb:
            await flush_pending_to_sheet(
                sheets, storage, chat_id, target_date, include_ticks=False
            )
        all_tasks = await sheets.fetch_all_tasks(target_date, force=force)
        trust_sheet = authoritative if authoritative is not None else has_wb
        tasks = storage.sync_day_tasks(
            chat_id, target_date, all_tasks, authoritative_sheet=trust_sheet
        )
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
    authoritative: bool | None = None,
) -> tuple[bool, str | None]:
    """Sync all dates present in the sheet (up to trailing N days) for rich stats."""
    try:
        has_wb = bool(getattr(sheets, "has_writeback", False))
        if has_wb:
            await flush_pending_to_sheet(
                sheets, storage, chat_id, include_ticks=False
            )
        all_tasks = await sheets.fetch_all_tasks(end_date, force=force)
        start_date = end_date - timedelta(days=days - 1)
        dates_in_sheet = sorted(
            {t.task_date for t in all_tasks if start_date <= t.task_date <= end_date}
        )
        trust_sheet = authoritative if authoritative is not None else has_wb
        for day in dates_in_sheet:
            storage.sync_day_tasks(
                chat_id,
                day,
                all_tasks,
                authoritative_sheet=trust_sheet,
            )
        return True, None
    except Exception as exc:
        logger.warning("Failed to sync recent history for %s: %s", chat_id, exc)
        return False, str(exc)


async def toggle_task_in_sheet(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_id: int,
) -> tuple[ChoreTask | None, str | None]:
    """Write toggled checkbox boolean to Google Sheets FIRST, updating SQLite only on confirmed success."""
    task = storage.get_task(chat_id, task_id)
    if task is None:
        return None, None

    desired_done = not task.done
    target_row = task.sheet_row

    if target_row <= 0:
        if hasattr(sheets, "write_new_tasks"):
            created_rows, add_err = await sheets.write_new_tasks(
                task_date=task.task_date,
                items=[(task.title, task.category)],
            )
        elif getattr(sheets, "has_writeback", False) and hasattr(sheets, "push_add_tasks"):
            created_rows = await sheets.push_add_tasks(
                task_date=task.task_date,
                items=[(task.title, task.category)],
            )
            add_err = (
                None
                if created_rows
                else (getattr(sheets, "last_error", None) or "Failed to create row in Google Sheet.")
            )
        else:
            created_rows = None
            add_err = (
                "Google Sheets write access is not configured. "
                "Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script."
            )

        if not created_rows or created_rows[0] <= 0:
            return None, add_err or "Failed to create task row in Google Sheet."
        target_row = created_rows[0]
        storage.mark_task_sheet_synced(chat_id, task.id, done=False, sheet_row=target_row)

    if hasattr(sheets, "write_task_done"):
        ok, actual_row, err = await sheets.write_task_done(
            row_number=target_row,
            task_date=task.task_date,
            title=task.title,
            done=desired_done,
        )
    elif getattr(sheets, "has_writeback", False):
        ok = await sheets.push_task_done(
            row_number=target_row,
            task_date=task.task_date,
            title=task.title,
            done=desired_done,
        )
        actual_row = target_row
        err = (
            None
            if ok
            else (getattr(sheets, "last_error", None) or "Failed to update checkbox in Google Sheet.")
        )
    else:
        ok = False
        actual_row = target_row
        err = (
            "Google Sheets write access is not configured. "
            "Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script."
        )

    if not ok:
        return None, err or "Failed to update checkbox in Google Sheet."

    updated = storage.set_task_done_synced(
        chat_id,
        task.id,
        done=desired_done,
        sheet_row=actual_row,
    )
    return updated, None


async def set_all_done_in_sheet(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_date: date,
    *,
    done: bool,
) -> tuple[list[ChoreTask] | None, str | None]:
    """Batch-write checkbox booleans for all tasks on task_date FIRST, updating SQLite only on success."""
    tasks = storage.get_day_tasks(chat_id, task_date)
    if not tasks:
        return [], None

    unsynced = [t for t in tasks if t.sheet_row <= 0]
    if unsynced:
        if hasattr(sheets, "write_new_tasks"):
            new_rows, add_err = await sheets.write_new_tasks(
                task_date=task_date,
                items=[(t.title, t.category) for t in unsynced],
            )
        elif getattr(sheets, "has_writeback", False) and hasattr(sheets, "push_add_tasks"):
            new_rows = await sheets.push_add_tasks(
                task_date=task_date,
                items=[(t.title, t.category) for t in unsynced],
            )
            add_err = None if new_rows else "Failed to create missing rows in Google Sheet."
        else:
            return (
                None,
                "Google Sheets write access is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script.",
            )

        if not new_rows or len(new_rows) != len(unsynced):
            return None, add_err or "Failed to create missing rows in Google Sheet."

        for task, r_num in zip(unsynced, new_rows):
            storage.mark_task_sheet_synced(chat_id, task.id, done=False, sheet_row=r_num)
        tasks = storage.get_day_tasks(chat_id, task_date)

    batch_pairs = [(t.sheet_row, t.title) for t in tasks if t.sheet_row > 0]
    if hasattr(sheets, "write_all_done"):
        ok, row_map, err = await sheets.write_all_done(
            task_date=task_date,
            tasks=batch_pairs,
            done=done,
        )
    elif getattr(sheets, "has_writeback", False) and hasattr(sheets, "push_set_all_done"):
        ok = await sheets.push_set_all_done(
            task_date=task_date,
            tasks=batch_pairs,
            done=done,
        )
        row_map = {}
        err = (
            None
            if ok
            else (getattr(sheets, "last_error", None) or "Failed to batch-update Google Sheet.")
        )
    elif getattr(sheets, "has_writeback", False):
        ok = True
        row_map = {}
        err = None
        for t in tasks:
            item_ok = await sheets.push_task_done(
                row_number=t.sheet_row,
                task_date=t.task_date,
                title=t.title,
                done=done,
            )
            if not item_ok:
                ok = False
                err = getattr(sheets, "last_error", None) or "Failed to update all rows in Google Sheet."
                break
    else:
        return (
            None,
            "Google Sheets write access is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script.",
        )

    if not ok:
        return None, err or "Failed to batch-update checkboxes in Google Sheet."

    tid_row_updates = {
        t.id: row_map[t.sheet_row]
        for t in tasks
        if t.sheet_row in row_map and row_map[t.sheet_row] > 0
    }
    storage.set_tasks_done_synced(
        chat_id,
        [t.id for t in tasks],
        done=done,
        row_updates=tid_row_updates,
    )
    return storage.get_day_tasks(chat_id, task_date), None


async def add_chores_to_sheet(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    target_date: date,
    items: list[tuple[str, str]],
) -> tuple[list[ChoreTask], str | None]:
    """Write one or more chores directly into Google Sheets for target_date, then persist with exact row numbers."""
    cleaned = [(t.strip(), c.strip()) for t, c in items if t and t.strip()]
    if not cleaned:
        return [], None

    if hasattr(sheets, "write_new_tasks"):
        assigned_rows, err = await sheets.write_new_tasks(
            task_date=target_date,
            items=cleaned,
        )
    elif getattr(sheets, "has_writeback", False) and hasattr(sheets, "push_add_tasks"):
        assigned_rows = await sheets.push_add_tasks(task_date=target_date, items=cleaned)
        err = (
            None
            if (assigned_rows and len(assigned_rows) == len(cleaned))
            else (getattr(sheets, "last_error", None) or "Failed to write chores to Google Sheet.")
        )
    else:
        return (
            [],
            "Google Sheets write access is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script.",
        )

    if not assigned_rows or len(assigned_rows) != len(cleaned):
        return [], err or "Failed to write chores to Google Sheet."

    existing_rows = {t.sheet_row for t in storage.get_day_tasks(chat_id, target_date)}
    created_tasks: list[ChoreTask] = []
    for (title, category), row_num in zip(cleaned, assigned_rows):
        if row_num in existing_rows and row_num > 0:
            # Row number shifted an existing cached task; perform a clean day re-sync below
            continue
        task = storage.add_task(
            chat_id,
            target_date,
            title,
            category,
            sheet_row=max(0, row_num),
            done=False,
        )
        created_tasks.append(task)

    if len(created_tasks) != len(cleaned):
        await sync_user_day(sheets, storage, chat_id, target_date, force=True)
        day_tasks = storage.get_day_tasks(chat_id, target_date)
        by_row = {t.sheet_row: t for t in day_tasks}
        created_tasks = [by_row[r] for r in assigned_rows if r in by_row]

    return created_tasks, None


async def toggle_task_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_id: int,
) -> ChoreTask | None:
    """Backward-compatible wrapper around toggle_task_in_sheet."""
    updated, _ = await toggle_task_in_sheet(sheets, storage, chat_id, task_id)
    return updated


async def set_all_done_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    task_date: date,
    *,
    done: bool,
) -> list[ChoreTask]:
    """Backward-compatible wrapper around set_all_done_in_sheet."""
    tasks, _ = await set_all_done_in_sheet(
        sheets, storage, chat_id, task_date, done=done
    )
    return tasks if tasks is not None else storage.get_day_tasks(chat_id, task_date)


async def add_chores_and_sync_back(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    target_date: date,
    items: list[tuple[str, str]],
) -> tuple[list[ChoreTask], bool]:
    """Backward-compatible wrapper around add_chores_to_sheet."""
    created, err = await add_chores_to_sheet(
        sheets, storage, chat_id, target_date, items
    )
    return created, (err is None and len(created) > 0)


async def persist_render_env_vars(
    apps_script_url: str,
    apps_script_secret: str | None = None,
    *,
    api_key: str | None = None,
    service_id: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[bool, str | None]:
    """Persist GOOGLE_APPS_SCRIPT_URL (and optional secret) to Render Environment Variables via Render API."""
    resolved_key = (
        api_key if api_key is not None else os.getenv("RENDER_API_KEY", "")
    ).strip()
    resolved_service = (
        service_id if service_id is not None else os.getenv("RENDER_SERVICE_ID", "")
    ).strip()
    if not resolved_key or not resolved_service:
        return False, None

    updates: list[tuple[str, str]] = [("GOOGLE_APPS_SCRIPT_URL", apps_script_url)]
    if apps_script_secret is not None:
        updates.append(("GOOGLE_APPS_SCRIPT_SECRET", apps_script_secret))

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))
    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        for env_key, env_val in updates:
            endpoint = (
                f"{_RENDER_API_BASE}/services/{quote(resolved_service, safe='')}"
                f"/env-vars/{quote(env_key, safe='')}"
            )
            resp = await client.put(endpoint, headers=headers, json={"value": env_val})
            if resp.status_code >= 400:
                detail = resp.text[:160].strip()
                err_msg = f"Render API HTTP {resp.status_code}" + (
                    f": {detail}" if detail else ""
                )
                logger.warning(
                    "Failed to auto-persist %s to Render service %s (%s)",
                    env_key,
                    resolved_service,
                    err_msg,
                )
                return False, err_msg
        logger.info(
            "Persisted GOOGLE_APPS_SCRIPT_URL to Render service %s environment variables",
            resolved_service,
        )
        return True, None
    except Exception as exc:
        logger.warning("Render API env-var update failed: %s", exc)
        return False, str(exc)
    finally:
        if owns_client:
            await client.aclose()


async def connect_writeback_url(
    sheets: GoogleSheetClient,
    storage: Storage,
    chat_id: int,
    url: str,
    secret: str | None = None,
    *,
    render_http_client: httpx.AsyncClient | None = None,
) -> tuple[bool, str, int]:
    """Validate and persist a Google Apps Script Web App URL, then flush pending tasks."""
    try:
        validated_url = validate_apps_script_url(url)
    except ValueError as exc:
        return False, str(exc), 0
    if not validated_url:
        return False, "GOOGLE_APPS_SCRIPT_URL cannot be empty.", 0
    cleaned_url = validated_url
    cleaned_secret = secret.strip() if secret is not None else None
    prev_url = getattr(sheets, "apps_script_url", None)
    prev_secret = getattr(sheets, "apps_script_secret", None)

    sheets.configure_writeback(cleaned_url, cleaned_secret)
    ok, info = await sheets.ping_writeback()
    if not ok:
        sheets.configure_writeback(prev_url, prev_secret)
        return False, info, 0

    storage.set_app_setting("apps_script_url", cleaned_url)
    is_workspace_db = storage.db_path.resolve().is_relative_to(BASE_DIR.resolve())
    if is_workspace_db:
        os.environ["GOOGLE_APPS_SCRIPT_URL"] = cleaned_url
        persist_env_var(
            "GOOGLE_APPS_SCRIPT_URL",
            cleaned_url,
            create_if_missing=not is_render_environment(),
        )
    if cleaned_secret is not None:
        storage.set_app_setting("apps_script_secret", cleaned_secret)
        if is_workspace_db:
            os.environ["GOOGLE_APPS_SCRIPT_SECRET"] = cleaned_secret
            persist_env_var(
                "GOOGLE_APPS_SCRIPT_SECRET",
                cleaned_secret,
                create_if_missing=not is_render_environment(),
            )

    already_render_synced = (
        storage.get_app_setting("apps_script_render_env_synced") == cleaned_url
        and cleaned_secret is None
    )
    if not already_render_synced or render_http_client is not None:
        render_saved, _ = await persist_render_env_vars(
            cleaned_url,
            cleaned_secret,
            http_client=render_http_client,
        )
        if render_saved:
            storage.set_app_setting("apps_script_render_env_synced", cleaned_url)

    flushed = await flush_pending_to_sheet(sheets, storage, chat_id, include_ticks=True)
    return True, info, flushed
