"""Tiny Telegram Bot API client (urllib, no dependencies)."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request


class TelegramError(Exception):
    def __init__(self, description: str, code: int | None = None):
        super().__init__(description)
        self.description = description
        self.code = code


def force_ipv4() -> None:
    original = socket.getaddrinfo

    def v4_only(host, port, family=0, type=0, proto=0, flags=0):
        if family in (0, socket.AF_UNSPEC):
            family = socket.AF_INET
        return original(host, port, family, type, proto, flags)

    socket.getaddrinfo = v4_only


class Telegram:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, _timeout: float = 30, **params):
        payload = {k: v for k, v in params.items() if v is not None}
        data = json.dumps(payload).encode("utf-8")
        for attempt in range(3):
            req = urllib.request.Request(
                self.base + method, data=data, headers={"Content-Type": "application/json"}
            )
            try:
                with urllib.request.urlopen(req, timeout=_timeout) as resp:
                    res = json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                try:
                    res = json.loads(exc.read())
                except ValueError:
                    raise TelegramError(f"HTTP {exc.code}", exc.code) from None
            if res.get("ok"):
                return res["result"]
            retry = (res.get("parameters") or {}).get("retry_after")
            if res.get("error_code") == 429 and retry and attempt < 2:
                time.sleep(min(int(retry), 30))
                continue
            raise TelegramError(res.get("description", "unknown error"), res.get("error_code"))

    # helpers ---------------------------------------------------------------
    def send(self, chat_id: int, text: str, markup: dict | None = None, notify: bool = True) -> dict:
        return self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_notification=not notify,
            link_preview_options={"is_disabled": True},
        )

    def edit(self, chat_id: int, message_id: int, text: str, markup: dict | None) -> dict:
        return self.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            reply_markup=markup,
            link_preview_options={"is_disabled": True},
        )

    def delete(self, chat_id: int, message_id: int) -> None:
        self.call("deleteMessage", chat_id=chat_id, message_id=message_id)

    def answer(self, callback_id: str, text: str | None = None, alert: bool = False) -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text, show_alert=alert)
