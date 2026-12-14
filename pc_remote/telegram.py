"""Telegram Bot API için bağımlılıksız, küçük bir istemci (long polling)."""

from __future__ import annotations

import json
import secrets
import socket
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://api.telegram.org"
# Fotoğraf olarak en fazla bu kadar gönderilebilir; büyüğü dosya olarak gider.
MAX_PHOTO_BYTES = 10_000_000
UPLOAD_TIMEOUT_S = 90.0


class TelegramError(Exception):
    """API bir hata döndürdü (ok=false)."""

    def __init__(self, code: int, description: str):
        super().__init__(f"Telegram {code}: {description}")
        self.code = code
        self.description = description


class NetworkError(Exception):
    """Ağ yok / zaman aşımı. Uykudan dönüşte bir süre normaldir."""


def multipart(fields: dict[str, Any], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    """multipart/form-data gövdesi. files: alan adı -> (dosya adı, içerik, içerik türü)."""
    boundary = secrets.token_hex(16)
    parts: list[bytes] = []
    for name, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    for name, (filename, data, content_type) in files.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode() + data + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class TelegramClient:
    def __init__(self, token: str, request_timeout_s: float = 15.0):
        self._token = token
        self._request_timeout_s = request_timeout_s

    def call(self, method: str, timeout_s: float | None = None, **params: Any) -> Any:
        payload = {k: v for k, v in params.items() if v is not None}
        body = json.dumps(payload).encode("utf-8")
        return self._post(method, body, "application/json", timeout_s)

    def _post(self, method: str, body: bytes, content_type: str, timeout_s: float | None) -> Any:
        request = urllib.request.Request(
            f"{API_BASE}/bot{self._token}/{method}",
            data=body,
            headers={"Content-Type": content_type},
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

    def edit_message_text(
        self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None
    ) -> dict:
        return self.call(
            "editMessageText", chat_id=chat_id, message_id=message_id, text=text,
            parse_mode="HTML", reply_markup=reply_markup, disable_web_page_preview=True,
        )

    def send_photos(self, chat_id: int, images: list[bytes], caption: str = "") -> None:
        """PNG'leri gönderir: biri fotoğraf, birden çoğu tek albüm olarak. Fotoğraf sınırını aşan
        olursa hepsi dosya olarak gider (Telegram fotoğrafı sıkıştırır, dosyayı olduğu gibi bırakır)."""
        as_files = any(len(png) > MAX_PHOTO_BYTES for png in images)
        kind, field = ("document", "document") if as_files else ("photo", "photo")
        if len(images) == 1:
            body, ctype = multipart(
                {"chat_id": chat_id, "caption": caption or None, "parse_mode": "HTML"},
                {field: ("ekran.png", images[0], "image/png")},
            )
            self._post("sendDocument" if as_files else "sendPhoto", body, ctype, UPLOAD_TIMEOUT_S)
            return
        media = [{"type": kind, "media": f"attach://ekran{i}"} for i in range(len(images))]
        if caption:
            media[0].update(caption=caption, parse_mode="HTML")
        body, ctype = multipart(
            {"chat_id": chat_id, "media": media},
            {f"ekran{i}": (f"ekran{i + 1}.png", png, "image/png") for i, png in enumerate(images)},
        )
        self._post("sendMediaGroup", body, ctype, UPLOAD_TIMEOUT_S)

    def send_chat_action(self, chat_id: int, action: str) -> bool:
        return self.call("sendChatAction", chat_id=chat_id, action=action)

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> bool:
        return self.call("answerCallbackQuery", callback_query_id=callback_query_id, text=text)

    def set_my_commands(self, commands: list[tuple[str, str]]) -> bool:
        return self.call(
            "setMyCommands",
            commands=[{"command": c, "description": d} for c, d in commands],
        )

    def get_me(self) -> dict:
        return self.call("getMe")
