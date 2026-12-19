"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

_SHEET_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9-_]+)")
_DOC_ID_RE = re.compile(r"/document/d/([a-zA-Z0-9-_]+)")
_RAW_ID_RE = re.compile(r"^[a-zA-Z0-9-_]{20,}$")
_GID_RE = re.compile(r"[?&#]gid=(\d+)")
_APPS_SCRIPT_URL_RE = re.compile(
    r"^https://script\.google(?:usercontent)?\.com/(?:(?:a/[^/]+/)?macros/s|a/macros/[^/]+/s)/[A-Za-z0-9_-]+/(?:exec|dev)(?:\?.*)?$"
)
_PLACEHOLDER_KEYS = {
    "your_new_api_key_here",
    "your_api_key",
    "your_api_key_here",
    "your_world_news_api_key_here",
    "paste_your_key_here",
    "changeme",
    "replace_me",
}


def extract_document_source(
    url_or_id: str, explicit_gid: str = ""
) -> tuple[str, str | None, str]:
    """Extract (document_id, optional_gid, doc_kind) from a Google Sheets or Google Docs URL/ID."""
    value = url_or_id.strip()
    if not value:
        raise ValueError("GOOGLE_SHEET_URL is required and cannot be empty.")

    doc_kind = "spreadsheet"
    if match := _SHEET_ID_RE.search(value):
        doc_id = match.group(1)
    elif doc_match := _DOC_ID_RE.search(value):
        doc_id = doc_match.group(1)
        doc_kind = "document"
    elif _RAW_ID_RE.match(value):
        doc_id = value
    else:
        raise ValueError(
            "GOOGLE_SHEET_URL must be a valid Google Sheets/Docs URL or document ID."
        )

    gid: str | None = explicit_gid.strip() or None
    if gid is None and doc_kind == "spreadsheet":
        gid_match = _GID_RE.search(value)
        if gid_match:
            gid = gid_match.group(1)

    return doc_id, gid, doc_kind


def extract_sheet_id_and_gid(sheet_url_or_id: str, explicit_gid: str = "") -> tuple[str, str | None]:
    """Extract Google Spreadsheet/Doc ID and optional tab GID from a share URL or ID."""
    doc_id, gid, _ = extract_document_source(sheet_url_or_id, explicit_gid)
    return doc_id, gid


def clean_apps_script_url(raw: str | None) -> str | None:
    """Normalize an Apps Script Web App URL by stripping whitespace and surrounding quotes."""
    if raw is None:
        return None
    cleaned = raw.strip().strip('"').strip("'").strip()
    return cleaned or None


def is_apps_script_url(url: str) -> bool:
    """Return True if url looks like a valid deployed Google Apps Script Web App endpoint."""
    cleaned = clean_apps_script_url(url)
    return bool(cleaned and _APPS_SCRIPT_URL_RE.match(cleaned))


def is_render_environment() -> bool:
    """Return True when running inside a Render service container."""
    return bool(
        os.getenv("RENDER", "").strip().lower() in {"1", "true", "yes"}
        or os.getenv("RENDER_SERVICE_ID", "").strip()
    )


def persist_env_var(
    key: str,
    value: str,
    env_path: Path | None = None,
    *,
    create_if_missing: bool = False,
) -> bool:
    """Best-effort update of a key=value line inside .env for local persistence."""
    target = env_path or (BASE_DIR / ".env")
    if not target.exists():
        if not create_if_missing:
            return False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"{key}={value}\n", encoding="utf-8")
            return True
        except OSError:
            return False
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
        prefix = f"{key}="
        replaced = False
        new_lines: list[str] = []
        for line in lines:
            if line.strip().startswith(prefix) or re.match(rf"^\s*{re.escape(key)}\s*=", line):
                new_lines.append(f"{key}={value}")
                replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(f"{key}={value}")
        target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def parse_time_hhmm(raw: str, *, setting_name: str = "TIME") -> tuple[int, int]:
    """Parse HH:MM (24-hour) into (hour, minute)."""
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid {setting_name} '{raw}'. Expected HH:MM (e.g. 07:00 or 23:00).")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{setting_name} out of range: '{raw}'.")
    return hour, minute


def parse_checkin_time(raw: str) -> tuple[int, int]:
    """Parse HH:MM (24-hour) into (hour, minute)."""
    return parse_time_hhmm(raw, setting_name="CHECKIN_TIME")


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


def _parse_service_account_blob(raw: str, *, base_dir: Path) -> dict[str, str]:
    """Parse a Google Service Account JSON string, base64-encoded JSON, or file path."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Service account configuration cannot be empty.")

    data: object = None
    if cleaned.startswith("{"):
        try:
            data = json.loads(cleaned, strict=False)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid GOOGLE_SERVICE_ACCOUNT_JSON: {exc}") from exc
    else:
        candidate_path = Path(cleaned)
        if not candidate_path.is_absolute():
            candidate_path = base_dir / candidate_path
        if len(cleaned) < 260 and candidate_path.is_file():
            try:
                data = json.loads(candidate_path.read_text(encoding="utf-8"), strict=False)
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"Failed to read service account JSON file: {exc}") from exc
        else:
            try:
                padded = cleaned + ("=" * (-len(cleaned) % 4))
                decoded = base64.b64decode(padded, validate=False).decode("utf-8")
                data = json.loads(decoded, strict=False)
            except Exception as exc:
                raise ValueError(
                    "GOOGLE_SERVICE_ACCOUNT_JSON must be valid JSON, base64-encoded JSON, or a valid file path."
                ) from exc

    if not isinstance(data, dict):
        raise ValueError("Google Service Account credentials must be a JSON object.")

    client_email = str(data.get("client_email") or "").strip()
    private_key = str(data.get("private_key") or "").replace("\\n", "\n").strip()
    token_uri = str(data.get("token_uri") or "https://oauth2.googleapis.com/token").strip()

    if not client_email or not private_key:
        raise ValueError(
            "Google Service Account JSON must include 'client_email' and 'private_key'."
        )

    return {
        "client_email": client_email,
        "private_key": private_key,
        "token_uri": token_uri or "https://oauth2.googleapis.com/token",
    }


def load_service_account_from_env(base_dir: Path = BASE_DIR) -> dict[str, str] | None:
    """Load optional Google Service Account credentials from environment variables."""
    inline_json = (
        os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
        or os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip()
        or os.getenv("GOOGLE_SERVICE_ACCOUNT_BASE64", "").strip()
    )
    if inline_json:
        return _parse_service_account_blob(inline_json, base_dir=base_dir)

    file_var = (
        os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    )
    if file_var:
        target = Path(file_var)
        if not target.is_absolute():
            target = base_dir / target
        if not target.is_file():
            raise ValueError(f"Google Service Account file not found: {target}")
        return _parse_service_account_blob(
            target.read_text(encoding="utf-8"), base_dir=base_dir
        )

    return None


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
    service_account_info: dict[str, str] | None = None
    health_host: str = "0.0.0.0"
    health_port: int | None = None
    news_api_key: str | None = None
    news_provider: str = "worldnews"
    news_language: str = "en"
    news_articles_per_page: int = 5
    news_cache_minutes: int = 15
    doc_kind: str = "spreadsheet"
    reminder_start_hour: int = 7
    reminder_start_minute: int = 0
    reminder_end_hour: int = 23
    reminder_end_minute: int = 0
    reminder_interval_minutes: int = 60

    @property
    def has_two_way_config(self) -> bool:
        return bool(self.service_account_info or self.apps_script_url)

    @property
    def csv_export_url(self) -> str:
        if self.doc_kind == "document":
            return f"https://docs.google.com/document/d/{self.sheet_id}/export?format=txt"
        base = f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/export?format=csv"
        if self.sheet_gid:
            return f"{base}&gid={self.sheet_gid}"
        return base

    @property
    def sheet_edit_url(self) -> str:
        if self.sheet_url.startswith(("https://", "http://")):
            if self.sheet_gid and "gid=" not in self.sheet_url and self.doc_kind == "spreadsheet":
                return f"{self.sheet_url}#gid={self.sheet_gid}"
            return self.sheet_url
        if self.doc_kind == "document":
            return f"https://docs.google.com/document/d/{self.sheet_id}/edit"
        if self.sheet_gid:
            return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/edit#gid={self.sheet_gid}"
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/edit"


def load_config(env_path: Path | None = None) -> Config:
    """Load and validate configuration from .env and process environment."""
    target_env = env_path or (BASE_DIR / ".env")
    if target_env.exists():
        load_dotenv(target_env, override=False)

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("TELEGRAM_BOT_TOKEN is required.")

    sheet_url = (
        os.getenv("GOOGLE_SHEET_URL", "").strip()
        or os.getenv("GOOGLE_SHEET_ID", "").strip()
        or os.getenv("GOOGLE_DOCS_URL", "").strip()
    )
    sheet_gid_env = os.getenv("GOOGLE_SHEET_GID", "").strip()
    sheet_id, sheet_gid, doc_kind = extract_document_source(sheet_url, sheet_gid_env)
    service_account_info = load_service_account_from_env(
        target_env.parent if env_path is not None else BASE_DIR
    )

    timezone_name = os.getenv("TIMEZONE", "Asia/Tashkent").strip() or "Asia/Tashkent"
    tz = ZoneInfo(timezone_name)

    checkin_hour, checkin_minute = parse_checkin_time(
        os.getenv("CHECKIN_TIME", "23:30")
    )
    reminder_start_hour, reminder_start_minute = parse_time_hhmm(
        os.getenv("TASK_REMINDER_START", "07:00"),
        setting_name="TASK_REMINDER_START",
    )
    reminder_end_hour, reminder_end_minute = parse_time_hhmm(
        os.getenv("TASK_REMINDER_END", "23:00"),
        setting_name="TASK_REMINDER_END",
    )
    reminder_interval_minutes = _parse_bounded_int(
        os.getenv("TASK_REMINDER_INTERVAL"),
        name="TASK_REMINDER_INTERVAL",
        default=60,
        minimum=15,
        maximum=720,
    )

    db_raw = os.getenv("DATABASE_PATH", "data/chores.sqlite3").strip() or "data/chores.sqlite3"
    db_path = Path(db_raw)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    allowed_chat_ids = _parse_chat_ids(os.getenv("ALLOWED_CHAT_IDS"))
    telegram_proxy = os.getenv("TELEGRAM_PROXY", "").strip() or None
    force_ipv4 = _parse_bool(os.getenv("FORCE_IPV4"), default=True)
    apps_script_url = clean_apps_script_url(
        os.getenv("GOOGLE_APPS_SCRIPT_URL", "").strip()
        or os.getenv("APPS_SCRIPT_URL", "").strip()
        or os.getenv("APPS_SCRIPT_WEBAPP_URL", "").strip()
    )
    apps_script_secret = (
        os.getenv("GOOGLE_APPS_SCRIPT_SECRET", "").strip()
        or os.getenv("APPS_SCRIPT_SECRET", "").strip()
        or None
    )
    log_level = (os.getenv("LOG_LEVEL", "INFO").strip() or "INFO").upper()
    health_host = os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0"
    health_port = _parse_optional_port(os.getenv("PORT"))

    raw_news_key = (
        os.getenv("NEWS_API_KEY", "").strip()
        or os.getenv("WORLD_NEWS_API_KEY", "").strip()
    )
    news_api_key = (
        None
        if (not raw_news_key or raw_news_key.lower() in _PLACEHOLDER_KEYS)
        else raw_news_key
    )
    news_provider = (os.getenv("NEWS_PROVIDER", "worldnews").strip() or "worldnews").lower()
    if news_provider not in {"worldnews", "gnews", "newsdata", "rss"}:
        raise ValueError(
            f"Invalid NEWS_PROVIDER '{news_provider}'. Expected 'worldnews', 'gnews', 'newsdata', or 'rss'."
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

    default_edit_url = (
        f"https://docs.google.com/document/d/{sheet_id}/edit"
        if doc_kind == "document"
        else f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
    )

    return Config(
        bot_token=bot_token,
        sheet_url=sheet_url or default_edit_url,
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
        service_account_info=service_account_info,
        health_host=health_host,
        health_port=health_port,
        news_api_key=news_api_key,
        news_provider=news_provider,
        news_language=news_language,
        news_articles_per_page=news_articles_per_page,
        news_cache_minutes=news_cache_minutes,
        doc_kind=doc_kind,
        reminder_start_hour=reminder_start_hour,
        reminder_start_minute=reminder_start_minute,
        reminder_end_hour=reminder_end_hour,
        reminder_end_minute=reminder_end_minute,
        reminder_interval_minutes=reminder_interval_minutes,
    )
