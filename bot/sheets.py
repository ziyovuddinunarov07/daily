"""Google Sheets CSV parser, live async fetcher, and optional 2-way write-back."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import time
from datetime import date, datetime
from typing import Iterable

import httpx

from bot.models import SheetTask

logger = logging.getLogger(__name__)

_DOT_DM_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.?$")
_DOT_DMY_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{2,4})\.?$")
_DASH_DM_RE = re.compile(r"^(\d{1,2})-(\d{1,2})(?:-(\d{2,4}))?$")
_SLASH_DM_RE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_WEEKDAY_PREFIX_OR_SUFFIX_RE = re.compile(
    r"(?:^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[,:\s-]+|\s*\((?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\)\s*$)",
    re.IGNORECASE,
)
_DOC_TASK_LINE_RE = re.compile(
    r"^(?:[-*•▪‣]|\d+[.)])\s*(?:(\[[xX✓✔✅ ]\]|[⬜✅☑✓✔])\s*)?(.+)$"
)
_DOC_CHECKBOX_ONLY_RE = re.compile(r"^(\[[xX✓✔✅ ]\]|[⬜✅☑✓✔])\s+(.+)$")

_MONTH_FORMATS = (
    "%d %b %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%B %d %Y",
    "%d-%b-%Y",
    "%d-%B-%Y",
)
_YEARLESS_MONTH_FORMATS = (
    "%d %b",
    "%d %B",
    "%b %d",
    "%B %d",
    "%d-%b",
    "%d-%B",
)

_TRUE_VALUES = {"true", "yes", "1", "done", "y", "x", "✓", "✅"}


def _resolve_year(month: int, reference_date: date) -> int:
    """Resolve yearless dates cleanly across Dec/Jan boundaries."""
    if month == 12 and reference_date.month == 1:
        return reference_date.year - 1
    if month == 1 and reference_date.month == 12:
        return reference_date.year + 1
    return reference_date.year


def _normalize_year(year: int) -> int:
    return 2000 + year if year < 100 else year


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_sheet_date(raw: str, reference_date: date) -> date | None:
    """Parse common Google Sheet / Google Docs date formats relative to reference_date."""
    text = raw.strip()
    if not text:
        return None
    text = _WEEKDAY_PREFIX_OR_SUFFIX_RE.sub("", text).strip(" :—–-#*")
    if not text:
        return None

    if m := _ISO_DATE_RE.match(text):
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    if m := _DOT_DMY_RE.match(text):
        day, month, year = int(m.group(1)), int(m.group(2)), _normalize_year(int(m.group(3)))
        return _safe_date(year, month, day)

    if m := _DOT_DM_RE.match(text):
        day, month = int(m.group(1)), int(m.group(2))
        return _safe_date(_resolve_year(month, reference_date), month, day)

    if m := _DASH_DM_RE.match(text):
        day, month = int(m.group(1)), int(m.group(2))
        year_raw = m.group(3)
        year = _normalize_year(int(year_raw)) if year_raw else _resolve_year(month, reference_date)
        return _safe_date(year, month, day)

    if m := _SLASH_DM_RE.match(text):
        first, second = int(m.group(1)), int(m.group(2))
        year_raw = m.group(3)
        # Prefer day-first (matches D.MM convention), fallback if second > 12
        day, month = (second, first) if second > 12 and first <= 12 else (first, second)
        year = _normalize_year(int(year_raw)) if year_raw else _resolve_year(month, reference_date)
        return _safe_date(year, month, day)

    cleaned = re.sub(r"[,\s]+", " ", text).strip()
    for fmt in _MONTH_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue

    for fmt in _YEARLESS_MONTH_FORMATS:
        try:
            # Parse with a leap year so '29 Feb' succeeds without Python 3.15 deprecation warnings
            parsed = datetime.strptime(f"{cleaned} 2024", f"{fmt} %Y")
            return _safe_date(_resolve_year(parsed.month, reference_date), parsed.month, parsed.day)
        except ValueError:
            continue

    return None


def parse_bool_cell(raw: str) -> bool:
    """Convert a Google Sheet checkbox/boolean cell into a Python bool."""
    return raw.strip().lower() in _TRUE_VALUES


def _find_column_indices(header: Iterable[str]) -> tuple[int, int, int | None, int | None]:
    """Detect column indices from header row with sensible fallbacks."""
    normalized = [col.strip().lower() for col in header]

    def find_first(candidates: tuple[str, ...]) -> int | None:
        for idx, name in enumerate(normalized):
            if any(cand == name or cand in name for cand in candidates):
                return idx
        return None

    day_idx = find_first(("day", "date"))
    task_idx = find_first(("task / activity", "task", "activity", "chore", "work", "todo"))
    cat_idx = find_first(("category", "tag", "group", "type"))
    done_idx = find_first(("done", "status", "completed", "check"))

    return (
        day_idx if day_idx is not None else 0,
        task_idx if task_idx is not None else 1,
        cat_idx if cat_idx is not None else (2 if len(normalized) > 2 else None),
        done_idx if done_idx is not None else (3 if len(normalized) > 3 else None),
    )


def parse_sheet_csv(csv_text: str, reference_date: date) -> list[SheetTask]:
    """Parse Google Sheet CSV text into a list of SheetTask records."""
    stripped = csv_text.lstrip("\ufeff")
    if not stripped.strip():
        return []

    rows = list(csv.reader(io.StringIO(stripped)))
    if not rows:
        return []

    day_idx, task_idx, cat_idx, done_idx = _find_column_indices(rows[0])
    tasks: list[SheetTask] = []
    last_seen_date: date | None = None

    for row_num, row in enumerate(rows[1:], start=2):
        day_cell = row[day_idx].strip() if day_idx < len(row) else ""
        if day_cell:
            parsed_date = parse_sheet_date(day_cell, reference_date)
            last_seen_date = parsed_date
        else:
            parsed_date = last_seen_date
        if parsed_date is None:
            continue

        title = row[task_idx].strip() if task_idx < len(row) else ""
        if not title:
            continue

        category = row[cat_idx].strip() if (cat_idx is not None and cat_idx < len(row)) else ""
        done_raw = row[done_idx] if (done_idx is not None and done_idx < len(row)) else ""
        tasks.append(
            SheetTask(
                task_date=parsed_date,
                row_number=row_num,
                title=title,
                category=category,
                sheet_done=parse_bool_cell(done_raw),
            )
        )

    return tasks


def parse_doc_text(doc_text: str, reference_date: date) -> list[SheetTask]:
    """Parse a Google Docs plain-text export organized by daily date headings and task lines."""
    stripped = doc_text.lstrip("\ufeff")
    if not stripped.strip():
        return []

    tasks: list[SheetTask] = []
    current_date: date | None = None

    for line_num, raw_line in enumerate(stripped.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        # Check if the line itself is a date heading (e.g. "17.12", "## 17 December 2026", "Thursday, 17.12:")
        heading_candidate = line.lstrip("#*•- ").rstrip(":")
        parsed_heading = parse_sheet_date(heading_candidate, reference_date)
        if parsed_heading is not None:
            current_date = parsed_heading
            continue

        # Also support inline "17.12: Read MBA book 10 pages" single-line format
        if ":" in line:
            left, right = line.split(":", 1)
            inline_date = parse_sheet_date(left.lstrip("#*•- ").strip(), reference_date)
            if inline_date is not None:
                current_date = inline_date
                line = right.strip()
                if not line:
                    continue

        if current_date is None:
            continue

        done = False
        title = line
        if m := _DOC_TASK_LINE_RE.match(line):
            marker = (m.group(1) or "").strip().lower()
            title = m.group(2).strip()
            done = any(ch in marker for ch in ("x", "✓", "✔", "✅", "☑"))
        elif m2 := _DOC_CHECKBOX_ONLY_RE.match(line):
            marker = m2.group(1).strip().lower()
            title = m2.group(2).strip()
            done = any(ch in marker for ch in ("x", "✓", "✔", "✅", "☑"))

        if not title:
            continue

        tasks.append(
            SheetTask(
                task_date=current_date,
                row_number=line_num,
                title=title,
                category="",
                sheet_done=done,
            )
        )

    return tasks


class GoogleSheetClient:
    """Resilient async client for fetching tasks from Google Sheets CSV export."""

    def __init__(
        self,
        csv_export_url: str,
        apps_script_url: str | None = None,
        apps_script_secret: str | None = None,
        *,
        sheet_id: str = "",
        sheet_gid: str | None = None,
        cache_ttl_seconds: float = 15.0,
        timeout_seconds: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.csv_export_url = csv_export_url
        self.apps_script_url = (apps_script_url or "").strip() or None
        self.apps_script_secret = (apps_script_secret or "").strip() or None
        self.sheet_id = sheet_id.strip()
        self.sheet_gid = (sheet_gid or "").strip() or None
        self.cache_ttl_seconds = cache_ttl_seconds
        self.timeout_seconds = timeout_seconds

        self._lock = asyncio.Lock()
        self._cached_tasks: list[SheetTask] | None = None
        self._cached_at: float = 0.0
        self._cached_ref_date: date | None = None
        self._client: httpx.AsyncClient | None = http_client
        self._owns_client: bool = http_client is None

    @property
    def has_writeback(self) -> bool:
        """Return True when 2-way Google Sheet write-back is configured."""
        return bool(self.apps_script_url)

    def configure_writeback(
        self,
        apps_script_url: str | None,
        apps_script_secret: str | None = None,
    ) -> None:
        """Configure or update the Apps Script Web App URL at runtime."""
        self.apps_script_url = (apps_script_url or "").strip() or None
        if apps_script_secret is not None:
            self.apps_script_secret = apps_script_secret.strip() or None
        self.invalidate_cache()

    def invalidate_cache(self) -> None:
        """Clear in-memory CSV task cache after mutating Google Sheets."""
        self._cached_tasks = None
        self._cached_at = 0.0

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={"User-Agent": "DailyChoresTelegramBot/1.0"},
            )
            self._owns_client = True
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def fetch_all_tasks(
        self,
        reference_date: date,
        *,
        force: bool = False,
    ) -> list[SheetTask]:
        """Fetch and parse all non-empty tasks from the Google Sheet."""
        async with self._lock:
            now = time.monotonic()
            if (
                not force
                and self._cached_tasks is not None
                and self._cached_ref_date == reference_date
                and (now - self._cached_at) < self.cache_ttl_seconds
            ):
                return list(self._cached_tasks)

            raw_text = await self._download_csv_with_retries()
            if "format=txt" in self.csv_export_url:
                tasks = parse_doc_text(raw_text, reference_date)
            else:
                tasks = parse_sheet_csv(raw_text, reference_date)
            self._cached_tasks = tasks
            self._cached_at = time.monotonic()
            self._cached_ref_date = reference_date
            return list(tasks)

    async def _download_csv_with_retries(self, attempts: int = 3) -> str:
        client = await self._get_client()
        last_exc: Exception | None = None

        for attempt in range(1, attempts + 1):
            try:
                response = await client.get(self.csv_export_url)
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                text = response.text
                if "text/html" in content_type and "<html" in text[:200].lower():
                    raise RuntimeError(
                        "Google Sheet returned HTML login page instead of CSV. "
                        "Make sure link sharing ('Anyone with the link can view') is enabled."
                    )
                return text
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Google Sheet fetch attempt %s/%s failed: %s", attempt, attempts, exc
                )
                if attempt < attempts:
                    await asyncio.sleep(0.8 * attempt)

        assert last_exc is not None
        raise last_exc

    async def _post_writeback(self, payload: dict[str, object]) -> dict[str, object]:
        """POST an action payload to the Google Apps Script Web App and validate JSON response."""
        if not self.apps_script_url:
            return {"ok": False, "error": "not_configured"}

        full_payload: dict[str, object] = {
            "secret": self.apps_script_secret or "",
            "sheet_id": self.sheet_id,
            "sheet_gid": self.sheet_gid or "",
            **payload,
        }
        client = await self._get_client()
        response = await client.post(self.apps_script_url, json=full_payload)
        response.raise_for_status()

        content_type = response.headers.get("content-type", "").lower()
        body_text = response.text.strip()
        if "text/html" in content_type or body_text[:30].lower().startswith(("<!doctype", "<html")):
            raise RuntimeError(
                "Apps Script returned an HTML sign-in page instead of JSON. "
                "Deploy the Web App with 'Who has access: Anyone'."
            )

        data = response.json()
        if not isinstance(data, dict):
            raise RuntimeError("Apps Script returned unexpected non-object JSON response.")
        return data

    async def ping_writeback(self) -> tuple[bool, str]:
        """Verify 2-way write-back connection to Google Sheets."""
        if not self.apps_script_url:
            return False, "Apps Script URL is not configured."
        try:
            data = await self._post_writeback({"action": "ping"})
            if data.get("ok") is True:
                ss_name = str(data.get("spreadsheet") or "Google Sheet").strip()
                tab_name = str(data.get("sheet") or "").strip()
                label = f"{ss_name} ({tab_name})" if tab_name else ss_name
                return True, label
            err = str(data.get("error") or "unknown_error")
            if err == "unauthorized":
                return False, "Secret token mismatch between Code.gs and GOOGLE_APPS_SCRIPT_SECRET."
            return False, f"Apps Script error: {err}"
        except Exception as exc:
            logger.warning("Apps Script ping failed: %s", exc)
            return False, str(exc)

    async def push_task_done(
        self,
        *,
        row_number: int,
        task_date: date,
        title: str,
        done: bool,
    ) -> bool:
        """Write Done checkbox state back to Google Sheets via Apps Script webhook."""
        if not self.apps_script_url:
            return False

        payload: dict[str, object] = {
            "action": "toggle",
            "row_number": row_number,
            "date": task_date.isoformat(),
            "day_dot": f"{task_date.day}.{task_date.month:02d}",
            "title": title,
            "done": done,
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                return True
            logger.warning(
                "2-way Google Sheet toggle rejected for '%s' (row %s): %s",
                title,
                row_number,
                data.get("error"),
            )
            return False
        except Exception as exc:
            logger.warning("2-way Google Sheet write-back failed (non-fatal): %s", exc)
            return False

    async def push_set_all_done(
        self,
        *,
        task_date: date,
        tasks: Iterable[tuple[int, str]],
        done: bool,
    ) -> bool:
        """Batch-write Done checkbox state for all tasks on a date in one request."""
        if not self.apps_script_url:
            return False

        items = [{"row_number": row_num, "title": title} for row_num, title in tasks]
        payload: dict[str, object] = {
            "action": "set_all",
            "date": task_date.isoformat(),
            "day_dot": f"{task_date.day}.{task_date.month:02d}",
            "done": done,
            "tasks": items,
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                return True
            # Fallback for older deployed Code.gs without 'set_all' action
            if str(data.get("error", "")).startswith(("unknown_action", "row_not_found")):
                all_ok = True
                for row_num, title in tasks:
                    ok = await self.push_task_done(
                        row_number=row_num,
                        task_date=task_date,
                        title=title,
                        done=done,
                    )
                    all_ok = all_ok and ok
                return all_ok
            logger.warning("2-way Google Sheet batch update rejected: %s", data.get("error"))
            return False
        except Exception as exc:
            logger.warning("2-way Google Sheet batch write-back failed (non-fatal): %s", exc)
            return False

    async def push_add_tasks(
        self,
        *,
        task_date: date,
        items: Iterable[tuple[str, str]],
    ) -> list[int] | None:
        """Add one or more new chores for task_date directly into Google Sheets."""
        if not self.apps_script_url:
            return None

        task_payloads = [
            {"title": title.strip(), "category": category.strip(), "done": False}
            for title, category in items
            if title.strip()
        ]
        if not task_payloads:
            return []

        payload: dict[str, object] = {
            "action": "add_tasks",
            "date": task_date.isoformat(),
            "day_dot": f"{task_date.day}.{task_date.month:02d}",
            "day_short": f"{task_date.day}.{task_date.month:02d}",
            "tasks": task_payloads,
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                raw_rows = data.get("rows")
                if isinstance(raw_rows, list):
                    return [int(r) for r in raw_rows]
                single_row = int(data.get("row") or 0)
                return [single_row] * len(task_payloads)
            logger.warning("2-way Google Sheet add_tasks rejected: %s", data.get("error"))
            return None
        except Exception as exc:
            logger.warning("2-way Google Sheet add_tasks failed (non-fatal): %s", exc)
            return None
