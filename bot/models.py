"""Typed domain models for the Daily Chores Bot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(slots=True)
class SheetTask:
    """A single task parsed directly from the Google Sheet CSV export."""

    task_date: date
    row_number: int
    title: str
    category: str
    sheet_done: bool


@dataclass(slots=True)
class ChoreTask:
    """A persisted task stored in SQLite for a specific user and date."""

    id: int
    chat_id: int
    task_date: date
    sheet_row: int
    title: str
    category: str
    done: bool
    sheet_done: bool
    is_active: bool = True
    updated_at: str = ""


@dataclass(slots=True)
class UserSettings:
    """Per-user preferences and scheduling state."""

    chat_id: int
    username: str = ""
    first_name: str = ""
    hourly_enabled: bool = True
    active_start_hour: int = 7
    active_end_hour: int = 23
    checkin_hour: int = 23
    checkin_minute: int = 30
    empty_day_mode: str = "once"  # "once" | "hourly" | "off"
    notify_when_all_done: bool = False
    snoozed_until: datetime | None = None
    is_active: bool = True


@dataclass(slots=True)
class DaySummary:
    """Aggregated completion summary for a single date."""

    task_date: date
    total: int
    completed: int
    pending: int
    tasks: list[ChoreTask] = field(default_factory=list)

    @property
    def percent(self) -> int:
        if self.total <= 0:
            return 0
        return round((self.completed / self.total) * 100)


@dataclass(slots=True)
class SyncResult:
    """Result of syncing a user's day (or sheet) from Google Sheets."""

    tasks: list[ChoreTask]
    from_cache: bool = False
    error: str | None = None
    fetched_rows: int = 0


@dataclass(slots=True)
class NewsArticle:
    """Normalized international news article ready for Telegram display."""

    article_id: str
    title: str
    summary: str
    source: str
    category_key: str
    category_label: str
    published_at: datetime
    corroborated_sources: tuple[str, ...] = ()
    is_reputable: bool = True


@dataclass(slots=True)
class NewsFeedResult:
    """Result of fetching a news category feed (with caching and error metadata)."""

    category_key: str
    articles: list[NewsArticle] = field(default_factory=list)
    from_cache: bool = False
    stale_cache: bool = False
    error_kind: str | None = None  # "missing_key" | "invalid_key" | "rate_limit" | "api_error"
    error_message: str | None = None
    fetched_at: datetime | None = None
