"""Google Sheets API v4 (Service Account), CSV parser, and Apps Script 2-way sync client."""

from __future__ import annotations

import asyncio
import base64
import csv
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import io
import json
import logging
import re
import time
from typing import Iterable, Sequence
from urllib.parse import quote

import httpx

from bot.config import clean_apps_script_url, validate_apps_script_url
from bot.models import SheetTask

logger = logging.getLogger(__name__)

_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"
_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
_DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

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


class SheetSyncError(RuntimeError):
    """Raised when reading or writing Google Sheets fails."""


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


def _normalize_title(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _col_letter(col_idx_zero_based: int) -> str:
    """Convert 0-based column index (0 -> A, 1 -> B, 2 -> C, ...) to A1 column letters."""
    idx = col_idx_zero_based + 1
    chars: list[str] = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _a1_range(sheet_title: str, cell_range: str) -> str:
    escaped = sheet_title.replace("'", "''")
    return f"'{escaped}'!{cell_range}"


def _safe_user_entered_text(text: str) -> str:
    """Prevent USER_ENTERED from interpreting leading =/+/-/@ chore titles as formulas."""
    if text.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def format_ddmm(d: date) -> str:
    """Format a date as DD.MM (e.g., 05.12, 18.12)."""
    return f"{d.day:02d}.{d.month:02d}"


def parse_sheet_date(raw: str, reference_date: date) -> date | None:
    """Parse common Google Sheet / Google Docs date formats relative to reference_date."""
    text = str(raw).strip()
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


def parse_bool_cell(raw: object) -> bool:
    """Convert a Google Sheet checkbox/boolean cell into a Python bool."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if raw is None:
        return False
    return str(raw).strip().lower() in _TRUE_VALUES


def _find_column_indices(header: Iterable[object]) -> tuple[int, int, int | None, int | None]:
    """Detect (day_idx, task_idx, cat_idx, done_idx) for 3-column (A:C) and 4-column (A:D) sheets."""
    normalized = [str(col).strip().lower() for col in header]

    def find_first(candidates: tuple[str, ...], *, exclude: set[int] = set()) -> int | None:
        for idx, name in enumerate(normalized):
            if idx in exclude or not name:
                continue
            if any(cand == name or cand in name for cand in candidates):
                return idx
        return None

    day_idx = find_first(("day", "date"))
    resolved_day = day_idx if day_idx is not None else 0

    task_idx = find_first(
        ("task / activity", "task", "activity", "chore", "work", "todo"),
        exclude={resolved_day},
    )
    resolved_task = task_idx if task_idx is not None else (1 if resolved_day != 1 else 0)

    used = {resolved_day, resolved_task}
    done_idx = find_first(("done", "status", "completed", "check"), exclude=used)
    cat_idx = find_first(
        ("category", "tag", "group", "type"),
        exclude=used | ({done_idx} if done_idx is not None else set()),
    )

    if done_idx is None:
        if cat_idx is not None and cat_idx == 2:
            done_idx = 3 if len(normalized) > 3 else None
        elif len(normalized) == 3:
            done_idx = 2
        elif len(normalized) > 3:
            done_idx = 3

    if cat_idx is None and len(normalized) > 3 and done_idx != 2 and 2 not in used:
        cat_idx = 2

    if cat_idx is not None and cat_idx == done_idx:
        cat_idx = None

    return resolved_day, resolved_task, cat_idx, done_idx


def parse_sheet_rows(
    rows: Sequence[Sequence[object]], reference_date: date
) -> list[SheetTask]:
    """Parse raw 2D sheet rows into SheetTask records with exact 1-based Google Sheets row numbers."""
    if not rows:
        return []

    first_cell = str(rows[0][0]).strip() if rows[0] else ""
    if first_cell and parse_sheet_date(first_cell, reference_date) is not None:
        day_idx, task_idx, cat_idx, done_idx = 0, 1, None, (2 if len(rows[0]) >= 3 else None)
        data_rows = rows
        start_row = 1
    else:
        day_idx, task_idx, cat_idx, done_idx = _find_column_indices(rows[0])
        data_rows = rows[1:]
        start_row = 2

    tasks: list[SheetTask] = []
    last_seen_date: date | None = None

    for row_num, row in enumerate(data_rows, start=start_row):
        day_cell = str(row[day_idx]).strip() if day_idx < len(row) else ""
        if day_cell:
            parsed_date = parse_sheet_date(day_cell, reference_date)
            last_seen_date = parsed_date
        else:
            parsed_date = last_seen_date
        if parsed_date is None:
            continue

        title = str(row[task_idx]).strip() if task_idx < len(row) else ""
        if not title:
            continue

        category = (
            str(row[cat_idx]).strip()
            if (cat_idx is not None and cat_idx < len(row))
            else ""
        )
        done_raw = row[done_idx] if (done_idx is not None and done_idx < len(row)) else False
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


def parse_sheet_csv(csv_text: str, reference_date: date) -> list[SheetTask]:
    """Parse Google Sheet CSV text into a list of SheetTask records."""
    stripped = csv_text.lstrip("\ufeff")
    if not stripped.strip():
        return []
    rows = list(csv.reader(io.StringIO(stripped)))
    return parse_sheet_rows(rows, reference_date)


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

        heading_candidate = line.lstrip("#*•- ").rstrip(":")
        parsed_heading = parse_sheet_date(heading_candidate, reference_date)
        if parsed_heading is not None:
            current_date = parsed_heading
            continue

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


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _read_der_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset + 2 > len(data):
        raise ValueError("Truncated ASN.1 DER structure in RSA private key.")
    tag = data[offset]
    first_len = data[offset + 1]
    if first_len < 0x80:
        length = first_len
        start = offset + 2
    else:
        num_bytes = first_len & 0x7F
        if num_bytes == 0 or offset + 2 + num_bytes > len(data):
            raise ValueError("Invalid ASN.1 DER length in RSA private key.")
        length = int.from_bytes(data[offset + 2 : offset + 2 + num_bytes], "big")
        start = offset + 2 + num_bytes
    end = start + length
    if end > len(data):
        raise ValueError("ASN.1 DER value exceeds key buffer.")
    return tag, data[start:end], end


def _read_der_children(seq_bytes: bytes) -> list[tuple[int, bytes]]:
    children: list[tuple[int, bytes]] = []
    pos = 0
    while pos < len(seq_bytes):
        tag, val, pos = _read_der_tlv(seq_bytes, pos)
        children.append((tag, val))
    return children


@dataclass(frozen=True, slots=True)
class _RsaPrivateKey:
    """Pure-Python RFC 8017 RSASSA-PKCS1-v1_5 SHA-256 signer for Google Service Account JWTs."""

    n: int
    e: int
    d: int
    p: int | None = None
    q: int | None = None
    dp: int | None = None
    dq: int | None = None
    qi: int | None = None

    @classmethod
    def from_pem(cls, pem_text: str) -> _RsaPrivateKey:
        normalized = pem_text.replace("\\n", "\n").strip()
        b64_lines = [
            line.strip()
            for line in normalized.splitlines()
            if line.strip() and not line.strip().startswith("-----")
        ]
        if not b64_lines:
            raise ValueError("PEM private_key contains no base64 payload.")
        der = base64.b64decode("".join(b64_lines))

        outer_tag, outer_body, _ = _read_der_tlv(der, 0)
        if outer_tag != 0x30:
            raise ValueError("Expected ASN.1 SEQUENCE at root of RSA private key.")
        outer_children = _read_der_children(outer_body)

        # PKCS#8 PrivateKeyInfo wraps PKCS#1 RSAPrivateKey inside child[2] OCTET STRING
        if (
            len(outer_children) >= 3
            and outer_children[0][0] == 0x02
            and outer_children[1][0] == 0x30
            and outer_children[2][0] == 0x04
        ):
            inner_tag, inner_body, _ = _read_der_tlv(outer_children[2][1], 0)
            if inner_tag != 0x30:
                raise ValueError("Invalid inner PKCS#1 RSAPrivateKey SEQUENCE.")
            rsa_children = _read_der_children(inner_body)
        else:
            rsa_children = outer_children

        ints = [int.from_bytes(val, "big") for tag, val in rsa_children if tag == 0x02]
        if len(ints) < 4:
            raise ValueError("RSA private key is missing required modulus/exponent fields.")

        _, n, e, d = ints[0], ints[1], ints[2], ints[3]
        if len(ints) >= 9 and ints[4] > 1 and ints[5] > 1:
            return cls(
                n=n,
                e=e,
                d=d,
                p=ints[4],
                q=ints[5],
                dp=ints[6],
                dq=ints[7],
                qi=ints[8],
            )
        return cls(n=n, e=e, d=d)

    def sign_rs256(self, message: bytes) -> bytes:
        digest = hashlib.sha256(message).digest()
        t = _SHA256_DIGEST_INFO_PREFIX + digest
        k = (self.n.bit_length() + 7) // 8
        if k < len(t) + 11:
            raise ValueError("RSA modulus size is too small for RS256 signing.")

        ps = b"\xff" * (k - len(t) - 3)
        em = b"\x00\x01" + ps + b"\x00" + t
        m_int = int.from_bytes(em, "big")

        if (
            self.p is not None
            and self.q is not None
            and self.dp is not None
            and self.dq is not None
            and self.qi is not None
        ):
            m1 = pow(m_int, self.dp, self.p)
            m2 = pow(m_int, self.dq, self.q)
            h = (self.qi * (m1 - m2)) % self.p
            s_int = m2 + h * self.q
        else:
            s_int = pow(m_int, self.d, self.n)

        if pow(s_int, self.e, self.n) != m_int:
            s_int = pow(m_int, self.d, self.n)
            if pow(s_int, self.e, self.n) != m_int:
                raise ValueError("RSA signature verification self-check failed.")

        return s_int.to_bytes(k, "big")


class _ServiceAccountTokenManager:
    """Async OAuth2 access token provider for a Google Service Account."""

    def __init__(self, info: dict[str, str]) -> None:
        self.client_email = str(info.get("client_email") or "").strip()
        self.token_uri = str(info.get("token_uri") or _DEFAULT_TOKEN_URI).strip() or _DEFAULT_TOKEN_URI
        private_key_pem = str(info.get("private_key") or "")
        if not self.client_email or not private_key_pem:
            raise ValueError("Service account requires 'client_email' and 'private_key'.")
        self._signer = _RsaPrivateKey.from_pem(private_key_pem)
        self._lock = asyncio.Lock()
        self._access_token: str | None = None
        self._expires_at_mono: float = 0.0

    def _build_assertion(self, now_epoch: int) -> str:
        header_b64 = _b64url_encode(
            json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
        )
        claims_b64 = _b64url_encode(
            json.dumps(
                {
                    "iss": self.client_email,
                    "scope": _SHEETS_SCOPE,
                    "aud": self.token_uri,
                    "iat": now_epoch,
                    "exp": now_epoch + 3600,
                },
                separators=(",", ":"),
            ).encode("utf-8")
        )
        signing_input = f"{header_b64}.{claims_b64}".encode("ascii")
        sig_b64 = _b64url_encode(self._signer.sign_rs256(signing_input))
        return f"{header_b64}.{claims_b64}.{sig_b64}"

    async def get_access_token(self, client: httpx.AsyncClient) -> str:
        async with self._lock:
            now_mono = time.monotonic()
            if self._access_token and now_mono < self._expires_at_mono:
                return self._access_token

            assertion = self._build_assertion(int(time.time()))
            response = await client.post(
                self.token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            if response.status_code >= 400:
                detail = ""
                try:
                    err_json = response.json()
                    detail = str(
                        err_json.get("error_description") or err_json.get("error") or ""
                    ).strip()
                except Exception:
                    detail = response.text[:160].strip()
                raise SheetSyncError(
                    f"Google OAuth authentication failed (HTTP {response.status_code})"
                    + (f": {detail}" if detail else ".")
                )

            payload = response.json()
            token = str(payload.get("access_token") or "").strip()
            if not token:
                raise SheetSyncError("Google OAuth token response did not include an access_token.")
            expires_in = int(payload.get("expires_in") or 3600)
            self._access_token = token
            self._expires_at_mono = time.monotonic() + max(60, expires_in - 60)
            return token


@dataclass(slots=True)
class _WorksheetMeta:
    spreadsheet_title: str
    sheet_id: int
    sheet_title: str
    row_count: int


def _describe_http_error(exc: Exception, *, service_account_email: str | None = None) -> str:
    """Format an API/network exception into a concise alert message suitable for Telegram."""
    if isinstance(exc, SheetSyncError):
        return str(exc)
    if isinstance(exc, httpx.TimeoutException):
        return "Google Sheets request timed out. Please try again."
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        api_msg = ""
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                err_obj = body.get("error")
                if isinstance(err_obj, dict):
                    api_msg = str(err_obj.get("message") or "").strip()
                elif isinstance(err_obj, str):
                    api_msg = err_obj.strip()
        except Exception:
            api_msg = ""

        if status == 401:
            return "Google Sheets authentication failed (HTTP 401). Check service account credentials."
        if status == 403:
            if service_account_email:
                return (
                    f"Permission denied (HTTP 403). Share the sheet as Editor with {service_account_email}."
                )
            return "Permission denied by Google Sheets (HTTP 403). Confirm Editor access on the spreadsheet."
        if status == 404:
            return "Google Sheet not found (HTTP 404). Check GOOGLE_SHEET_URL and GOOGLE_SHEET_GID."
        if status == 405:
            return (
                "HTTP 405 Method Not Allowed: GOOGLE_SHEET_URL takes the spreadsheet link, while "
                "GOOGLE_APPS_SCRIPT_URL requires the deployed Apps Script Web App URL "
                "(https://script.google.com/macros/s/.../exec)."
            )
        if status == 429:
            return "Google Sheets API rate limit reached (HTTP 429). Please retry in a few seconds."
        if api_msg:
            return f"Google Sheets API error (HTTP {status}): {api_msg[:120]}"
        return f"Google Sheets API error (HTTP {status})."
    if isinstance(exc, httpx.RequestError):
        return "Network error reaching Google Sheets. Please try again."
    return str(exc)[:160] or "Unknown Google Sheets sync error."


class GoogleSheetClient:
    """Async client supporting direct Google Sheets API v4 (Service Account), Apps Script, and CSV."""

    def __init__(
        self,
        csv_export_url: str,
        apps_script_url: str | None = None,
        apps_script_secret: str | None = None,
        *,
        sheet_id: str = "",
        sheet_gid: str | None = None,
        service_account_info: dict[str, str] | None = None,
        cache_ttl_seconds: float = 15.0,
        timeout_seconds: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.csv_export_url = csv_export_url
        self.apps_script_url = clean_apps_script_url(apps_script_url)
        self.apps_script_secret = (apps_script_secret or "").strip() or None
        self.sheet_id = sheet_id.strip()
        self.sheet_gid = (sheet_gid or "").strip() or None
        self.cache_ttl_seconds = cache_ttl_seconds
        self.timeout_seconds = timeout_seconds

        self._token_manager: _ServiceAccountTokenManager | None = (
            _ServiceAccountTokenManager(service_account_info)
            if service_account_info
            else None
        )
        self._worksheet_meta: _WorksheetMeta | None = None
        self.last_error: str | None = None

        self._lock = asyncio.Lock()
        self._cached_tasks: list[SheetTask] | None = None
        self._cached_at: float = 0.0
        self._cached_ref_date: date | None = None
        self._client: httpx.AsyncClient | None = http_client
        self._owns_client: bool = http_client is None

    @property
    def has_service_account(self) -> bool:
        return self._token_manager is not None and bool(self.sheet_id)

    @property
    def service_account_email(self) -> str | None:
        return self._token_manager.client_email if self._token_manager else None

    @property
    def has_writeback(self) -> bool:
        """Return True when 2-way Google Sheet write-back is configured."""
        return self.has_service_account or bool(self.apps_script_url)

    def configure_writeback(
        self,
        apps_script_url: str | None,
        apps_script_secret: str | None = None,
    ) -> None:
        """Configure or update the Apps Script Web App URL at runtime."""
        self.apps_script_url = clean_apps_script_url(apps_script_url)
        if apps_script_secret is not None:
            self.apps_script_secret = apps_script_secret.strip() or None
        self.invalidate_cache()

    def invalidate_cache(self) -> None:
        """Clear in-memory task cache after mutating Google Sheets."""
        self._cached_tasks = None
        self._cached_at = 0.0

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(self.timeout_seconds),
                headers={"User-Agent": "DailyChoresTelegramBot/2.0"},
            )
            self._owns_client = True
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def _sheets_api_request(
        self,
        method: str,
        path: str,
        *,
        params: Sequence[tuple[str, str]] | dict[str, str] | None = None,
        json_body: dict[str, object] | None = None,
    ) -> dict[str, object]:
        assert self._token_manager is not None
        client = await self._get_client()
        token = await self._token_manager.get_access_token(client)
        url = f"{_SHEETS_API_BASE}/{self.sheet_id}{path}"
        response = await client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise SheetSyncError("Unexpected non-object JSON response from Google Sheets API.")
        return data

    async def _resolve_worksheet(self, *, refresh: bool = False) -> _WorksheetMeta:
        if self._worksheet_meta is not None and not refresh:
            return self._worksheet_meta

        data = await self._sheets_api_request(
            "GET",
            "",
            params={
                "fields": "properties.title,sheets.properties(sheetId,title,index,gridProperties.rowCount)"
            },
        )
        ss_props = data.get("properties")
        ss_title = (
            str(ss_props.get("title") or "Google Sheet").strip()
            if isinstance(ss_props, dict)
            else "Google Sheet"
        )
        raw_sheets = data.get("sheets")
        if not isinstance(raw_sheets, list) or not raw_sheets:
            raise SheetSyncError("Spreadsheet contains no worksheet tabs.")

        target_props: dict[str, object] | None = None
        if self.sheet_gid is not None:
            try:
                wanted_gid = int(self.sheet_gid)
            except ValueError as exc:
                raise SheetSyncError(f"Invalid GOOGLE_SHEET_GID '{self.sheet_gid}'.") from exc
            for entry in raw_sheets:
                props = entry.get("properties") if isinstance(entry, dict) else None
                if isinstance(props, dict) and int(props.get("sheetId", -1)) == wanted_gid:
                    target_props = props
                    break
            if target_props is None:
                raise SheetSyncError(
                    f"Worksheet tab gid={wanted_gid} was not found in Google Sheet '{ss_title}'."
                )
        else:
            first_entry = raw_sheets[0]
            props = first_entry.get("properties") if isinstance(first_entry, dict) else None
            if isinstance(props, dict):
                target_props = props

        if target_props is None:
            raise SheetSyncError("Could not resolve target worksheet properties.")

        grid_props = target_props.get("gridProperties")
        row_count = (
            int(grid_props.get("rowCount") or 1000)
            if isinstance(grid_props, dict)
            else 1000
        )
        meta = _WorksheetMeta(
            spreadsheet_title=ss_title,
            sheet_id=int(target_props["sheetId"]),
            sheet_title=str(target_props.get("title") or "Sheet1"),
            row_count=row_count,
        )
        self._worksheet_meta = meta
        return meta

    async def _fetch_sheet_grid(self) -> tuple[_WorksheetMeta, list[list[str]]]:
        meta = await self._resolve_worksheet()
        encoded_range = quote(_a1_range(meta.sheet_title, "A:Z"), safe="")
        data = await self._sheets_api_request(
            "GET",
            f"/values/{encoded_range}",
            params={"valueRenderOption": "FORMATTED_VALUE"},
        )
        raw_values = data.get("values")
        if not isinstance(raw_values, list):
            return meta, []
        rows = [
            [str(cell) for cell in row] if isinstance(row, list) else []
            for row in raw_values
        ]
        return meta, rows

    async def fetch_all_tasks(
        self,
        reference_date: date,
        *,
        force: bool = False,
    ) -> list[SheetTask]:
        """Fetch and parse all non-empty tasks from Google Sheets (fresh A-C values)."""
        async with self._lock:
            now = time.monotonic()
            if (
                not force
                and self._cached_tasks is not None
                and self._cached_ref_date == reference_date
                and (now - self._cached_at) < self.cache_ttl_seconds
            ):
                return list(self._cached_tasks)

            if self.has_service_account and "format=txt" not in self.csv_export_url:
                _, rows = await self._fetch_sheet_grid()
                tasks = parse_sheet_rows(rows, reference_date)
            else:
                raw_text = await self._download_csv_with_retries(no_cache=force)
                if "format=txt" in self.csv_export_url:
                    tasks = parse_doc_text(raw_text, reference_date)
                else:
                    tasks = parse_sheet_csv(raw_text, reference_date)

            self._cached_tasks = tasks
            self._cached_at = time.monotonic()
            self._cached_ref_date = reference_date
            return list(tasks)

    async def _download_csv_with_retries(
        self, attempts: int = 3, *, no_cache: bool = False
    ) -> str:
        client = await self._get_client()
        last_exc: Exception | None = None
        req_headers = (
            {"Cache-Control": "no-cache", "Pragma": "no-cache"} if no_cache else None
        )

        for attempt in range(1, attempts + 1):
            try:
                response = await client.get(self.csv_export_url, headers=req_headers)
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                text = response.text
                if "text/html" in content_type and "<html" in text[:200].lower():
                    raise RuntimeError(
                        "Google Sheet returned HTML login page instead of CSV. "
                        "Enable link sharing ('Anyone with the link can view') or configure GOOGLE_SERVICE_ACCOUNT_JSON."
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
        try:
            validated_url = validate_apps_script_url(self.apps_script_url)
        except ValueError as exc:
            raise SheetSyncError(str(exc)) from exc
        if not validated_url:
            return {"ok": False, "error": "not_configured"}

        full_payload: dict[str, object] = {
            "secret": self.apps_script_secret or "",
            "sheet_id": self.sheet_id,
            "sheet_gid": self.sheet_gid or "",
            **payload,
        }
        client = await self._get_client()
        response = await client.post(validated_url, json=full_payload)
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
        if self.has_service_account:
            try:
                meta = await self._resolve_worksheet(refresh=True)
                return True, f"{meta.spreadsheet_title} ({meta.sheet_title})"
            except Exception as exc:
                err = _describe_http_error(exc, service_account_email=self.service_account_email)
                logger.warning("Google Sheets API ping failed: %s", err)
                return False, err

        if not self.apps_script_url:
            return (
                False,
                "Google Sheets write access is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON or /connect Apps Script.",
            )
        try:
            data = await self._post_writeback({"action": "ping"})
            if data.get("ok") is True:
                remote_gid = data.get("sheet_gid")
                if (
                    self.sheet_gid is None
                    and remote_gid is not None
                    and str(remote_gid).strip().isdigit()
                ):
                    self.sheet_gid = str(remote_gid).strip()
                    if "format=csv" in self.csv_export_url and "gid=" not in self.csv_export_url:
                        self.csv_export_url = f"{self.csv_export_url}&gid={self.sheet_gid}"
                        self.invalidate_cache()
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
            return False, _describe_http_error(exc)

    def _locate_row_in_grid(
        self,
        rows: Sequence[Sequence[str]],
        *,
        day_idx: int,
        task_idx: int,
        row_number: int,
        task_date: date,
        title: str,
    ) -> int | None:
        """Match a task reliably by exact 1-based sheet row number, with safe shift relocation if edited externally."""
        want_title = _normalize_title(title)

        if 2 <= row_number <= len(rows):
            candidate_row = rows[row_number - 1]
            cell_title = (
                _normalize_title(candidate_row[task_idx])
                if task_idx < len(candidate_row)
                else ""
            )
            if cell_title and (not want_title or cell_title == want_title):
                return row_number

        if not want_title:
            return None

        carry_date: date | None = None
        fallback_row: int | None = None
        for idx in range(1, len(rows)):
            r = rows[idx]
            day_cell = r[day_idx].strip() if day_idx < len(r) else ""
            if day_cell:
                carry_date = parse_sheet_date(day_cell, task_date)
            cell_title = _normalize_title(r[task_idx]) if task_idx < len(r) else ""
            if cell_title and cell_title == want_title:
                if carry_date == task_date:
                    return idx + 1
                if fallback_row is None:
                    fallback_row = idx + 1
        return fallback_row

    async def write_task_done(
        self,
        *,
        row_number: int,
        task_date: date,
        title: str,
        done: bool,
    ) -> tuple[bool, int, str | None]:
        """Write boolean TRUE/FALSE to Column C (Done) for exact row_number. Returns (ok, row_number, error)."""
        if not self.has_writeback:
            err = (
                "Google Sheets write access is not configured. "
                "Set GOOGLE_SERVICE_ACCOUNT_JSON (with Editor access) or /connect Apps Script."
            )
            self.last_error = err
            return False, row_number, err

        if self.has_service_account:
            try:
                meta = await self._resolve_worksheet()
                resolved_row: int | None = None
                done_col_idx = 2

                if row_number >= 2:
                    batch_ranges = [
                        ("ranges", _a1_range(meta.sheet_title, "A1:Z1")),
                        ("ranges", _a1_range(meta.sheet_title, f"A{row_number}:Z{row_number}")),
                        ("valueRenderOption", "FORMATTED_VALUE"),
                    ]
                    batch_data = await self._sheets_api_request(
                        "GET", "/values:batchGet", params=batch_ranges
                    )
                    val_ranges = batch_data.get("valueRanges")
                    if isinstance(val_ranges, list) and len(val_ranges) >= 2:
                        hdr_vals = (
                            val_ranges[0].get("values", [[]])
                            if isinstance(val_ranges[0], dict)
                            else [[]]
                        )
                        header_row = hdr_vals[0] if hdr_vals else []
                        _, task_idx, _, detected_done = _find_column_indices(header_row)
                        done_col_idx = detected_done if detected_done is not None else 2

                        row_vals = (
                            val_ranges[1].get("values", [])
                            if isinstance(val_ranges[1], dict)
                            else []
                        )
                        target_cells = row_vals[0] if row_vals else []
                        cell_title = (
                            _normalize_title(str(target_cells[task_idx]))
                            if task_idx < len(target_cells)
                            else ""
                        )
                        want_title = _normalize_title(title)
                        if cell_title and (not want_title or cell_title == want_title):
                            resolved_row = row_number

                if resolved_row is None:
                    meta, all_rows = await self._fetch_sheet_grid()
                    if not all_rows:
                        err = "Google Sheet is empty."
                        self.last_error = err
                        return False, row_number, err
                    day_idx, task_idx, _, detected_done = _find_column_indices(all_rows[0])
                    done_col_idx = detected_done if detected_done is not None else 2
                    resolved_row = self._locate_row_in_grid(
                        all_rows,
                        day_idx=day_idx,
                        task_idx=task_idx,
                        row_number=row_number,
                        task_date=task_date,
                        title=title,
                    )

                if resolved_row is None or resolved_row < 2:
                    err = "Matching chore row was not found in Google Sheet. Tap 🔄 Sync to refresh."
                    self.last_error = err
                    return False, row_number, err

                done_col_letter = _col_letter(done_col_idx)
                cell_a1 = _a1_range(meta.sheet_title, f"{done_col_letter}{resolved_row}")
                await self._sheets_api_request(
                    "PUT",
                    f"/values/{quote(cell_a1, safe='')}",
                    params={"valueInputOption": "USER_ENTERED"},
                    json_body={"values": [[bool(done)]]},
                )
                self.invalidate_cache()
                self.last_error = None
                return True, resolved_row, None
            except Exception as exc:
                err = _describe_http_error(exc, service_account_email=self.service_account_email)
                self.last_error = err
                logger.warning(
                    "Google Sheets API checkbox update failed for '%s' (row %s): %s",
                    title,
                    row_number,
                    err,
                )
                return False, row_number, err

        payload: dict[str, object] = {
            "action": "toggle",
            "row_number": row_number,
            "date": task_date.isoformat(),
            "day_dot": format_ddmm(task_date),
            "title": title,
            "done": bool(done),
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                self.last_error = None
                actual_row = int(data.get("row") or row_number)
                return True, actual_row, None
            raw_err = str(data.get("error") or "write_rejected")
            err = (
                "Matching row not found in Google Sheet. Tap 🔄 Sync to refresh."
                if raw_err == "row_not_found"
                else f"Google Sheet error: {raw_err}"
            )
            self.last_error = err
            logger.warning(
                "2-way Google Sheet toggle rejected for '%s' (row %s): %s",
                title,
                row_number,
                raw_err,
            )
            return False, row_number, err
        except Exception as exc:
            err = _describe_http_error(exc)
            self.last_error = err
            logger.warning("2-way Google Sheet write-back failed: %s", err)
            return False, row_number, err

    async def write_all_done(
        self,
        *,
        task_date: date,
        tasks: Iterable[tuple[int, str]],
        done: bool,
    ) -> tuple[bool, dict[int, int], str | None]:
        """Batch-update all task checkboxes for task_date in a single Sheets API call."""
        task_items = list(tasks)
        if not task_items:
            return True, {}, None

        if not self.has_writeback:
            err = (
                "Google Sheets write access is not configured. "
                "Set GOOGLE_SERVICE_ACCOUNT_JSON (with Editor access) or /connect Apps Script."
            )
            self.last_error = err
            return False, {}, err

        if self.has_service_account:
            try:
                meta, all_rows = await self._fetch_sheet_grid()
                if not all_rows:
                    err = "Google Sheet is empty."
                    self.last_error = err
                    return False, {}, err

                day_idx, task_idx, _, detected_done = _find_column_indices(all_rows[0])
                done_col_idx = detected_done if detected_done is not None else 2
                done_col_letter = _col_letter(done_col_idx)

                row_map: dict[int, int] = {}
                batch_entries: list[dict[str, object]] = []
                used_rows: set[int] = set()

                for orig_row, title in task_items:
                    resolved = self._locate_row_in_grid(
                        all_rows,
                        day_idx=day_idx,
                        task_idx=task_idx,
                        row_number=orig_row,
                        task_date=task_date,
                        title=title,
                    )
                    if resolved is None or resolved in used_rows:
                        err = f"Row for '{title[:40]}' was not found in Google Sheet. Tap 🔄 Sync."
                        self.last_error = err
                        return False, {}, err
                    used_rows.add(resolved)
                    row_map[orig_row] = resolved
                    batch_entries.append(
                        {
                            "range": _a1_range(meta.sheet_title, f"{done_col_letter}{resolved}"),
                            "values": [[bool(done)]],
                        }
                    )

                await self._sheets_api_request(
                    "POST",
                    "/values:batchUpdate",
                    json_body={
                        "valueInputOption": "USER_ENTERED",
                        "data": batch_entries,
                    },
                )
                self.invalidate_cache()
                self.last_error = None
                return True, row_map, None
            except Exception as exc:
                err = _describe_http_error(exc, service_account_email=self.service_account_email)
                self.last_error = err
                logger.warning("Google Sheets API batch checkbox update failed: %s", err)
                return False, {}, err

        items = [{"row_number": row_num, "title": title} for row_num, title in task_items]
        payload: dict[str, object] = {
            "action": "set_all",
            "date": task_date.isoformat(),
            "day_dot": format_ddmm(task_date),
            "done": bool(done),
            "tasks": items,
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                self.last_error = None
                raw_map = data.get("row_map")
                parsed_map = (
                    {
                        int(k): int(v)
                        for k, v in raw_map.items()
                        if str(k).isdigit() and str(v).isdigit()
                    }
                    if isinstance(raw_map, dict)
                    else {}
                )
                return True, parsed_map, None
            if str(data.get("error", "")).startswith(("unknown_action", "row_not_found")):
                all_ok = True
                for row_num, title in task_items:
                    ok = await self.push_task_done(
                        row_number=row_num,
                        task_date=task_date,
                        title=title,
                        done=done,
                    )
                    all_ok = all_ok and ok
                if all_ok:
                    self.last_error = None
                    return True, {}, None
                return False, {}, self.last_error or "Failed to update all rows in Google Sheet."
            err = f"Google Sheet batch update error: {data.get('error')}"
            self.last_error = err
            logger.warning("2-way Google Sheet batch update rejected: %s", data.get("error"))
            return False, {}, err
        except Exception as exc:
            err = _describe_http_error(exc)
            self.last_error = err
            logger.warning("2-way Google Sheet batch write-back failed: %s", err)
            return False, {}, err

    async def write_new_tasks(
        self,
        *,
        task_date: date,
        items: Iterable[tuple[str, str]],
    ) -> tuple[list[int] | None, str | None]:
        """Write new chores for task_date into Google Sheets (placeholder rows first, then chronological insert)."""
        cleaned = [
            (title.strip(), category.strip())
            for title, category in items
            if title and title.strip()
        ]
        if not cleaned:
            return [], None

        if not self.has_writeback:
            err = (
                "Google Sheets write access is not configured. "
                "Set GOOGLE_SERVICE_ACCOUNT_JSON (with Editor access) or /connect Apps Script."
            )
            self.last_error = err
            return None, err

        if self.has_service_account:
            try:
                meta, all_rows = await self._fetch_sheet_grid()
                if not all_rows:
                    await self._sheets_api_request(
                        "PUT",
                        f"/values/{quote(_a1_range(meta.sheet_title, 'A1:C1'), safe='')}",
                        params={"valueInputOption": "RAW"},
                        json_body={"values": [["Day", "Task / Activity", "Done"]]},
                    )
                    all_rows = [["Day", "Task / Activity", "Done"]]

                day_idx, task_idx, cat_idx, detected_done = _find_column_indices(all_rows[0])
                done_col_idx = detected_done if detected_done is not None else 2

                day_col_letter = _col_letter(day_idx)
                task_col_letter = _col_letter(task_idx)
                cat_col_letter = _col_letter(cat_idx) if cat_idx is not None else None
                done_col_letter = _col_letter(done_col_idx)

                empty_placeholder_rows: list[int] = []
                last_row_for_target: int = 0
                existing_day_label: str = ""
                first_later_date_row: int = 0
                last_dated_or_nonempty_row: int = 1
                carry_date: date | None = None

                for idx in range(1, len(all_rows)):
                    row_num = idx + 1
                    row = all_rows[idx]
                    raw_day = row[day_idx].strip() if day_idx < len(row) else ""
                    raw_task = row[task_idx].strip() if task_idx < len(row) else ""

                    explicit_date: date | None = None
                    if raw_day:
                        explicit_date = parse_sheet_date(raw_day, task_date)
                        carry_date = explicit_date
                    row_date = explicit_date if raw_day else (carry_date if raw_task else None)

                    if raw_day or raw_task:
                        last_dated_or_nonempty_row = row_num

                    if row_date == task_date:
                        last_row_for_target = row_num
                        if raw_day and not existing_day_label:
                            existing_day_label = raw_day
                        if explicit_date == task_date and not raw_task:
                            empty_placeholder_rows.append(row_num)
                    elif (
                        row_date is not None
                        and row_date > task_date
                        and first_later_date_row == 0
                    ):
                        first_later_date_row = row_num

                day_label = existing_day_label or format_ddmm(task_date)
                fill_count = min(len(cleaned), len(empty_placeholder_rows))
                placeholder_items = cleaned[:fill_count]
                overflow_items = cleaned[fill_count:]

                assigned_rows: list[int] = []
                value_updates: list[dict[str, object]] = []

                for slot_row, (title, category) in zip(
                    empty_placeholder_rows[:fill_count], placeholder_items
                ):
                    assigned_rows.append(slot_row)
                    value_updates.append(
                        {
                            "range": _a1_range(meta.sheet_title, f"{task_col_letter}{slot_row}"),
                            "values": [[_safe_user_entered_text(title)]],
                        }
                    )
                    if cat_col_letter and category:
                        value_updates.append(
                            {
                                "range": _a1_range(meta.sheet_title, f"{cat_col_letter}{slot_row}"),
                                "values": [[_safe_user_entered_text(category)]],
                            }
                        )
                    value_updates.append(
                        {
                            "range": _a1_range(meta.sheet_title, f"{done_col_letter}{slot_row}"),
                            "values": [[False]],
                        }
                    )

                if overflow_items:
                    insert_count = len(overflow_items)
                    if last_row_for_target >= 2:
                        insert_start_row = last_row_for_target + 1
                    elif first_later_date_row >= 2:
                        insert_start_row = first_later_date_row
                    else:
                        insert_start_row = last_dated_or_nonempty_row + 1

                    start_idx = insert_start_row - 1  # 0-based inclusive
                    end_idx = start_idx + insert_count  # 0-based exclusive
                    structural_requests: list[dict[str, object]] = []

                    if start_idx < meta.row_count:
                        structural_requests.append(
                            {
                                "insertDimension": {
                                    "range": {
                                        "sheetId": meta.sheet_id,
                                        "dimension": "ROWS",
                                        "startIndex": start_idx,
                                        "endIndex": end_idx,
                                    },
                                    "inheritFromBefore": start_idx > 1,
                                }
                            }
                        )
                        meta.row_count += insert_count
                    else:
                        needed = end_idx - meta.row_count
                        if needed > 0:
                            structural_requests.append(
                                {
                                    "appendDimension": {
                                        "sheetId": meta.sheet_id,
                                        "dimension": "ROWS",
                                        "length": needed,
                                    }
                                }
                            )
                            if meta.row_count >= 2:
                                structural_requests.append(
                                    {
                                        "copyPaste": {
                                            "source": {
                                                "sheetId": meta.sheet_id,
                                                "startRowIndex": meta.row_count - 1,
                                                "endRowIndex": meta.row_count,
                                                "startColumnIndex": 0,
                                                "endColumnIndex": max(done_col_idx + 1, 3),
                                            },
                                            "destination": {
                                                "sheetId": meta.sheet_id,
                                                "startRowIndex": start_idx,
                                                "endRowIndex": end_idx,
                                                "startColumnIndex": 0,
                                                "endColumnIndex": max(done_col_idx + 1, 3),
                                            },
                                            "pasteType": "PASTE_FORMAT",
                                        }
                                    }
                                )
                            meta.row_count = end_idx

                    # Keep Column A formatted as plain text so DD.MM (e.g. 20.10 / 22.12) never turns into float
                    structural_requests.append(
                        {
                            "repeatCell": {
                                "range": {
                                    "sheetId": meta.sheet_id,
                                    "startRowIndex": start_idx,
                                    "endRowIndex": end_idx,
                                    "startColumnIndex": day_idx,
                                    "endColumnIndex": day_idx + 1,
                                },
                                "cell": {
                                    "userEnteredFormat": {
                                        "numberFormat": {"type": "TEXT"}
                                    }
                                },
                                "fields": "userEnteredFormat.numberFormat",
                            }
                        }
                    )
                    # Guarantee real Google Sheets checkbox data validation on Column C (Done)
                    structural_requests.append(
                        {
                            "setDataValidation": {
                                "range": {
                                    "sheetId": meta.sheet_id,
                                    "startRowIndex": start_idx,
                                    "endRowIndex": end_idx,
                                    "startColumnIndex": done_col_idx,
                                    "endColumnIndex": done_col_idx + 1,
                                },
                                "rule": {
                                    "condition": {"type": "BOOLEAN"},
                                    "strict": True,
                                },
                            }
                        }
                    )

                    await self._sheets_api_request(
                        "POST",
                        ":batchUpdate",
                        json_body={"requests": structural_requests},
                    )

                    for offset, (title, category) in enumerate(overflow_items):
                        new_row = insert_start_row + offset
                        assigned_rows.append(new_row)
                        value_updates.append(
                            {
                                "range": _a1_range(meta.sheet_title, f"{day_col_letter}{new_row}"),
                                "values": [[_safe_user_entered_text(day_label)]],
                            }
                        )
                        value_updates.append(
                            {
                                "range": _a1_range(meta.sheet_title, f"{task_col_letter}{new_row}"),
                                "values": [[_safe_user_entered_text(title)]],
                            }
                        )
                        if cat_col_letter and category:
                            value_updates.append(
                                {
                                    "range": _a1_range(meta.sheet_title, f"{cat_col_letter}{new_row}"),
                                    "values": [[_safe_user_entered_text(category)]],
                                }
                            )
                        value_updates.append(
                            {
                                "range": _a1_range(meta.sheet_title, f"{done_col_letter}{new_row}"),
                                "values": [[False]],
                            }
                        )

                await self._sheets_api_request(
                    "POST",
                    "/values:batchUpdate",
                    json_body={
                        "valueInputOption": "USER_ENTERED",
                        "data": value_updates,
                    },
                )
                self.invalidate_cache()
                self.last_error = None
                return assigned_rows, None
            except Exception as exc:
                err = _describe_http_error(exc, service_account_email=self.service_account_email)
                self.last_error = err
                logger.warning("Google Sheets API add_tasks failed: %s", err)
                return None, err

        task_payloads = [
            {"title": title, "category": category, "done": False}
            for title, category in cleaned
        ]
        payload: dict[str, object] = {
            "action": "add_tasks",
            "date": task_date.isoformat(),
            "day_dot": format_ddmm(task_date),
            "day_short": format_ddmm(task_date),
            "tasks": task_payloads,
        }
        try:
            data = await self._post_writeback(payload)
            if data.get("ok") is True:
                self.invalidate_cache()
                self.last_error = None
                raw_rows = data.get("rows")
                if isinstance(raw_rows, list):
                    return [int(r) for r in raw_rows], None
                single_row = int(data.get("row") or 0)
                return [single_row] * len(task_payloads), None
            err = f"Google Sheet add_tasks error: {data.get('error')}"
            self.last_error = err
            logger.warning("2-way Google Sheet add_tasks rejected: %s", data.get("error"))
            return None, err
        except Exception as exc:
            err = _describe_http_error(exc)
            self.last_error = err
            logger.warning("2-way Google Sheet add_tasks failed: %s", err)
            return None, err

    async def push_task_done(
        self,
        *,
        row_number: int,
        task_date: date,
        title: str,
        done: bool,
    ) -> bool:
        """Write Done checkbox state back to Google Sheets."""
        ok, _, _ = await self.write_task_done(
            row_number=row_number,
            task_date=task_date,
            title=title,
            done=done,
        )
        return ok

    async def push_set_all_done(
        self,
        *,
        task_date: date,
        tasks: Iterable[tuple[int, str]],
        done: bool,
    ) -> bool:
        """Batch-write Done checkbox state for all tasks on a date in one request."""
        ok, _, _ = await self.write_all_done(
            task_date=task_date,
            tasks=tasks,
            done=done,
        )
        return ok

    async def push_add_tasks(
        self,
        *,
        task_date: date,
        items: Iterable[tuple[str, str]],
    ) -> list[int] | None:
        """Add one or more new chores for task_date directly into Google Sheets."""
        rows, _ = await self.write_new_tasks(task_date=task_date, items=items)
        return rows
