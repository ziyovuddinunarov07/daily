"""Google Sheet access.

Read : public CSV export (no setup, no auth).
Write: the Apps Script web app in apps_script/Code.gs (Google does not allow
       anonymous writes, even when the share link is "Anyone can edit").

Layout: A = date (e.g. 21.12), B = task, C = checkbox.
"""
from __future__ import annotations

import csv
import io
import json
import re
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import date

UA = {"User-Agent": "daily-tasks-bot/2.0"}
_DMY = re.compile(r"^(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?\.?$")
_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u00b7\u25ab\u25aa\ufe0f]+\s*|\d{1,2}[.)]\s+)")
TRUE_VALUES = {"TRUE", "1", "YES", "DONE", "X", "\u2713", "\u2714", "\u2705"}


class SheetError(Exception):
    pass


def norm(text: str) -> str:
    return " ".join(str(text).split()).lower()


def task_key(title: str) -> str:
    return f"{zlib.crc32(norm(title).encode('utf-8')) & 0xFFFFFF:06x}"


@dataclass
class Task:
    row: int  # 1-based sheet row; 0 while a new task is still being written
    day: date
    title: str
    done: bool

    @property
    def key(self) -> str:
        return task_key(self.title)


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_day(text: str, today: date) -> date | None:
    """Parse '21.12', '21.12.2026', '21/12', '2026-12-21'. Year = nearest to today."""
    text = text.strip()
    m = _ISO.match(text)
    if m:
        return _safe_date(int(m[1]), int(m[2]), int(m[3]))
    m = _DMY.match(text)
    if not m:
        return None
    day, month = int(m[1]), int(m[2])
    if m[3]:
        year = int(m[3])
        return _safe_date(year + 2000 if year < 100 else year, month, day)
    # A number cell typed as "5.10" is shown as "5.1" by Sheets -> also consider October.
    months = [1, 10] if m[2] == "1" else [month]
    cands = [
        c
        for mo in months
        for y in (today.year - 1, today.year, today.year + 1)
        if (c := _safe_date(y, mo, day))
    ]
    return min(cands, key=lambda c: abs((c - today).days)) if cands else None


def parse_csv(text: str, today: date) -> list[Task]:
    tasks: list[Task] = []
    current: date | None = None
    for row_no, cells in enumerate(csv.reader(io.StringIO(text)), start=1):
        a = cells[0].strip() if cells else ""
        b = cells[1].strip() if len(cells) > 1 else ""
        c = cells[2].strip().upper() if len(cells) > 2 else ""
        if a:  # blank A = merged cell / same day as above
            current = parse_day(a, today)
        if b and current:
            tasks.append(Task(row_no, current, b, c in TRUE_VALUES))
    return tasks


def split_titles(text: str) -> list[str]:
    """One task per line; strips bullets / numbering."""
    out = []
    for line in text.splitlines():
        line = _BULLET.sub("", line).strip()
        if line:
            out.append(line[:300])
    return out


class SheetClient:
    def __init__(self, cfg):
        self.csv_url = (
            f"https://docs.google.com/spreadsheets/d/{cfg.sheet_id}/export?format=csv&gid={cfg.sheet_gid}"
        )
        self.script_url = cfg.script_url
        self.secret = cfg.script_secret

    @property
    def writable(self) -> bool:
        return bool(self.script_url)

    def fetch(self, today: date) -> list[Task]:
        req = urllib.request.Request(self.csv_url, headers=UA)
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8-sig")
        if text.lstrip()[:1] == "<":
            raise SheetError("sheet is not shared (got a login page). Share: Anyone with the link")
        return parse_csv(text, today)

    def _post(self, payload: dict) -> dict:
        if not self.script_url:
            raise SheetError("APPS_SCRIPT_URL is not set")
        payload["secret"] = self.secret
        req = urllib.request.Request(
            self.script_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={**UA, "Content-Type": "application/json"},
        )
        # Apps Script answers 302 -> urllib follows it with GET, which is what Google expects.
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", "replace")
        try:
            res = json.loads(body)
        except ValueError:
            raise SheetError("Apps Script did not return JSON (deploy as Web app, access: Anyone)") from None
        if not res.get("ok"):
            raise SheetError(str(res.get("error") or "unknown Apps Script error"))
        return res

    def set_done(self, day: date, row: int, title: str, done: bool) -> dict:
        return self._post({"action": "set", "date": day.isoformat(), "row": row, "title": title, "done": done})

    def add(self, day: date, titles: list[str]) -> dict:
        return self._post({"action": "add", "date": day.isoformat(), "titles": titles})

    def ping(self) -> dict:
        return self._post({"action": "ping"})
