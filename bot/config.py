"""Settings from environment variables / .env file."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import time, timedelta, timezone, tzinfo
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """Minimal .env loader. Real environment variables win over the file."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def parse_hhmm(value: str) -> time:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m:
        raise SystemExit(f"Bad time {value!r}: expected HH:MM")
    return time(int(m[1]), int(m[2]))


def parse_tz(name: str) -> tzinfo:
    name = name.strip() or "Asia/Tashkent"
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:
        pass
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", name)
    if m:
        delta = timedelta(hours=int(m[2]), minutes=int(m[3] or 0))
        return timezone(delta if m[1] == "+" else -delta)
    fixed = {"Asia/Tashkent": 5, "Asia/Samarkand": 5, "UTC": 0}
    if name in fixed:
        return timezone(timedelta(hours=fixed[name]), name)
    raise SystemExit(f"Unknown timezone {name!r}: run `pip install tzdata` or use an offset like +05:00")


def sheet_id_from(value: str) -> str:
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", value)
    return m[1] if m else value.strip()


@dataclass(frozen=True)
class Config:
    token: str
    sheet_id: str
    sheet_gid: str
    script_url: str
    script_secret: str
    owner_chat_id: int | None
    tz: tzinfo
    day_start: time
    day_end: time
    urgent_from: time
    urgent_below: int
    sync_seconds: int
    state_file: Path
    log_file: Path
    port: int | None
    force_ipv4: bool
    log_level: str


def load_config(env_file: Path | None = None) -> Config:
    load_dotenv(env_file or ROOT / ".env")
    env = os.environ.get

    token = env("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing (.env)")
    sheet_url = env("GOOGLE_SHEET_URL", "").strip()
    if not sheet_url:
        raise SystemExit("GOOGLE_SHEET_URL is missing (.env)")

    gid = env("GOOGLE_SHEET_GID", "").strip()
    if not gid:
        m = re.search(r"[#&?]gid=(\d+)", sheet_url)
        gid = m[1] if m else "0"

    owner = env("OWNER_CHAT_ID", "").strip()
    port = env("PORT", "").strip()

    def path(key: str, default: str) -> Path:
        p = Path(env(key, "").strip() or default)
        return p if p.is_absolute() else ROOT / p

    return Config(
        token=token,
        sheet_id=sheet_id_from(sheet_url),
        sheet_gid=gid,
        script_url=env("APPS_SCRIPT_URL", "").strip(),
        script_secret=env("APPS_SCRIPT_SECRET", "").strip(),
        owner_chat_id=int(owner) if owner.lstrip("-").isdigit() else None,
        tz=parse_tz(env("TIMEZONE", "Asia/Tashkent")),
        day_start=parse_hhmm(env("REMIND_FROM", "07:00")),
        day_end=parse_hhmm(env("REMIND_UNTIL", "23:00")),
        urgent_from=parse_hhmm(env("URGENT_FROM", "12:00")),
        urgent_below=int(env("URGENT_BELOW_PERCENT", "50")),
        sync_seconds=max(15, int(env("SHEET_SYNC_SECONDS", "30"))),
        state_file=path("STATE_FILE", "data/state.json"),
        log_file=path("LOG_FILE", "logs/bot.log"),
        port=int(port) if port.isdigit() else None,
        force_ipv4=env("FORCE_IPV4", "false").strip().lower() in ("1", "true", "yes"),
        log_level=env("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
