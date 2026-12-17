"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

_SHEET_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9-_]+)")
_RAW_ID_RE = re.compile(r"^[a-zA-Z0-9-_]{20,}$")
_GID_RE = re.compile(r"[?&#]gid=(\d+)")


def extract_sheet_id_and_gid(sheet_url_or_id: str, explicit_gid: str = "") -> tuple[str, str | None]:
    """Extract Google Spreadsheet ID and optional tab GID from a share URL or ID."""
    value = sheet_url_or_id.strip()
    if not value:
        raise ValueError("GOOGLE_SHEET_URL is required and cannot be empty.")

    match = _SHEET_ID_RE.search(value)
    if match:
        sheet_id = match.group(1)
    elif _RAW_ID_RE.match(value):
        sheet_id = value
    else:
        raise ValueError(
            "GOOGLE_SHEET_URL must be a valid Google Sheets URL or spreadsheet ID."
        )

    gid: str | None = explicit_gid.strip() or None
    if gid is None:
        gid_match = _GID_RE.search(value)
        if gid_match:
            gid = gid_match.group(1)

    return sheet_id, gid


def parse_checkin_time(raw: str) -> tuple[int, int]:
    """Parse HH:MM (24-hour) into (hour, minute)."""
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid CHECKIN_TIME '{raw}'. Expected HH:MM (e.g. 23:30).")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"CHECKIN_TIME out of range: '{raw}'.")
    return hour, minute


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_chat_ids(raw: str | None) -> frozenset[int]:
    if not raw or not raw.strip():
        return frozenset()
    result: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            result.add(int(cleaned))
    return frozenset(result)


def _parse_optional_port(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        port = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid PORT '{raw}'. Expected an integer between 1 and 65535.") from exc
    if not (1 <= port <= 65535):
        raise ValueError(f"PORT out of range: '{raw}'. Expected 1..65535.")
    return port


def _parse_bounded_int(
    raw: str | None,
    *,
    name: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid {name} '{raw}'. Expected an integer.") from exc
    if not (minimum <= value <= maximum):
        raise ValueError(f"{name} out of range: '{raw}'. Expected {minimum}..{maximum}.")
    return value


@dataclass(frozen=True, slots=True)
class Config:
    """Immutable runtime configuration."""

    bot_token: str
    sheet_url: str
    sheet_id: str
    sheet_gid: str | None
    timezone_name: str
    tz: ZoneInfo
    checkin_hour: int
    checkin_minute: int
    database_path: Path
    allowed_chat_ids: frozenset[int]
    telegram_proxy: str | None
    force_ipv4: bool
    apps_script_url: str | None
    apps_script_secret: str | None
    log_level: str
    health_host: str = "0.0.0.0"
    health_port: int | None = None
    news_api_key: str | None = None
    news_provider: str = "worldnews"
    news_language: str = "en"
    news_articles_per_page: int = 5
    news_cache_minutes: int = 15

    @property
    def csv_export_url(self) -> str:
        base = f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/export?format=csv"
        if self.sheet_gid:
            return f"{base}&gid={self.sheet_gid}"
        return base

    @property
    def sheet_edit_url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/edit"


def load_config(env_path: Path | None = None) -> Config:
    """Load and validate configuration from .env and process environment."""
    target_env = env_path or (BASE_DIR / ".env")
    if target_env.exists():
        load_dotenv(target_env, override=False)

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required.")

    sheet_url = os.getenv("GOOGLE_SHEET_URL", "").strip()
    sheet_gid_env = os.getenv("GOOGLE_SHEET_GID", "").strip()
    sheet_id, sheet_gid = extract_sheet_id_and_gid(sheet_url, sheet_gid_env)

    timezone_name = os.getenv("TIMEZONE", "Asia/Tashkent").strip() or "Asia/Tashkent"
    tz = ZoneInfo(timezone_name)

    checkin_hour, checkin_minute = parse_checkin_time(
        os.getenv("CHECKIN_TIME", "23:30")
    )

    db_raw = os.getenv("DATABASE_PATH", "data/chores.sqlite3").strip() or "data/chores.sqlite3"
    db_path = Path(db_raw)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    allowed_chat_ids = _parse_chat_ids(os.getenv("ALLOWED_CHAT_IDS"))
    telegram_proxy = os.getenv("TELEGRAM_PROXY", "").strip() or None
    force_ipv4 = _parse_bool(os.getenv("FORCE_IPV4"), default=True)
    apps_script_url = os.getenv("GOOGLE_APPS_SCRIPT_URL", "").strip() or None
    apps_script_secret = os.getenv("GOOGLE_APPS_SCRIPT_SECRET", "").strip() or None
    log_level = (os.getenv("LOG_LEVEL", "INFO").strip() or "INFO").upper()
    health_host = os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0"
    health_port = _parse_optional_port(os.getenv("PORT"))

    news_api_key = (
        os.getenv("NEWS_API_KEY", "").strip()
        or os.getenv("WORLD_NEWS_API_KEY", "").strip()
        or None
    )
    news_provider = (os.getenv("NEWS_PROVIDER", "worldnews").strip() or "worldnews").lower()
    if news_provider not in {"worldnews", "gnews", "newsdata"}:
        raise ValueError(
            f"Invalid NEWS_PROVIDER '{news_provider}'. Expected 'worldnews', 'gnews', or 'newsdata'."
        )
    news_language = (os.getenv("NEWS_LANGUAGE", "en").strip() or "en").lower()
    news_articles_per_page = _parse_bounded_int(
        os.getenv("NEWS_ARTICLES_PER_PAGE"),
        name="NEWS_ARTICLES_PER_PAGE",
        default=5,
        minimum=1,
        maximum=10,
    )
    news_cache_minutes = _parse_bounded_int(
        os.getenv("NEWS_CACHE_MINUTES"),
        name="NEWS_CACHE_MINUTES",
        default=15,
        minimum=1,
        maximum=180,
    )

    return Config(
        bot_token=bot_token,
        sheet_url=sheet_url or f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit",
        sheet_id=sheet_id,
        sheet_gid=sheet_gid,
        timezone_name=timezone_name,
        tz=tz,
        checkin_hour=checkin_hour,
        checkin_minute=checkin_minute,
        database_path=db_path,
        allowed_chat_ids=allowed_chat_ids,
        telegram_proxy=telegram_proxy,
        force_ipv4=force_ipv4,
        apps_script_url=apps_script_url,
        apps_script_secret=apps_script_secret,
        log_level=log_level,
        health_host=health_host,
        health_port=health_port,
        news_api_key=news_api_key,
        news_provider=news_provider,
        news_language=news_language,
        news_articles_per_page=news_articles_per_page,
        news_cache_minutes=news_cache_minutes,
    )
