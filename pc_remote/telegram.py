"""Telegram Bot API için bağımlılıksız, küçük bir istemci (long polling)."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://api.telegram.org"


class TelegramError(Exception):
    """API bir hata döndürdü (ok=false)."""

    def __init__(self, code: int, description: str):
        super().__init__(f"Telegram {code}: {description}")
        self.code = code
        self.description = description


class NetworkError(Exception):
    """Ağ yok / zaman aşımı. Uykudan dönüşte bir süre normaldir."""


class TelegramClient:
    def __init__(self, token: str, request_timeout_s: float = 15.0):
        self._token = token
        self._request_timeout_s = request_timeout_s

    def call(self, method: str, timeout_s: float | None = None, **params: Any) -> Any:
        payload = {k: v for k, v in params.items() if v is not None}
        request = urllib.request.Request(
            f"{API_BASE}/bot{self._token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_s or self._request_timeout_s) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            # Telegram hata durumunda da JSON gövde döner (401, 409, 429 ...).
            body = exc.read()
            if not body:
                raise TelegramError(exc.code, exc.reason or "HTTP hatası") from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            # Hata metninde URL (dolayısıyla token) olmasın diye yalnızca türünü aktarıyoruz.
            reason = getattr(exc, "reason", exc)
            raise NetworkError(f"{type(exc).__name__}: {reason}") from None

        try:
            data = json.loads(body)
        except ValueError:
            raise NetworkError("Telegram'dan geçersiz yanıt geldi") from None
        if not data.get("ok"):
            raise TelegramError(data.get("error_code", 0), data.get("description", "bilinmeyen hata"))
        return data["result"]

    def get_updates(self, offset: int | None, timeout_s: int = 30, limit: int = 100) -> list[dict]:
        return self.call(
            "getUpdates",
            timeout_s=timeout_s + 15,
            offset=offset,
            timeout=timeout_s,
            limit=limit,
            allowed_updates=["message", "callback_query"],
        )

    def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
        return self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )

    def edit_message_text(self, chat_id: int, message_id: int, text: str) -> dict:
        return self.call(
            "editMessageText", chat_id=chat_id, message_id=message_id, text=text, parse_mode="HTML"
        )

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> bool:
        return self.call("answerCallbackQuery", callback_query_id=callback_query_id, text=text)

    def set_my_commands(self, commands: list[tuple[str, str]]) -> bool:
        return self.call(
            "setMyCommands",
            commands=[{"command": c, "description": d} for c, d in commands],
        )

    def get_me(self) -> dict:
        return self.call("getMe")
