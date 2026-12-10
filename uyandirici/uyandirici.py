"""Uyandırıcı: evde sürekli açık duran telefonda (Termux) çalışır.

Telegram'dan /uyandir gelince yerel ağa Wake-on-LAN "sihirli paketi" gönderir.
Tek dosya, yalnızca Python standart kütüphanesi. Ayarlar yanındaki uyandirici.env dosyasında.

    python uyandirici.py          botu çalıştır
    python uyandirici.py test     Telegram'a bağlanmadan bir WoL paketi gönder
"""

from __future__ import annotations

import json
import logging
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_PATH = HERE / "uyandirici.env"
API_BASE = "https://api.telegram.org"
WOL_PORTS = (9, 7)

log = logging.getLogger("uyandirici")

KEYBOARD = {
    "keyboard": [[{"text": "☀️ Uyandır"}], [{"text": "📶 Uyandırıcı durumu"}]],
    "resize_keyboard": True,
    "is_persistent": True,
}
BUTTONS = {"☀️ Uyandır": "uyandir", "📶 Uyandırıcı durumu": "durum"}
HELP_TEXT = (
    "☀️ <b>Uyandırıcı</b>\n\n"
    "/uyandir — uyuyan ya da kapalı PC'yi uyandır\n"
    "/durum — bu telefon çalışıyor mu\n\n"
    "PC uyanınca <b>PC Remote</b> botundan haber gelir."
)


# --- Wake-on-LAN --------------------------------------------------------------------------

def parse_mac(mac: str) -> bytes:
    hex_digits = re.sub(r"[^0-9A-Fa-f]", "", mac)
    if len(hex_digits) != 12:
        raise ValueError(f"Geçersiz MAC adresi: {mac!r}")
    return bytes.fromhex(hex_digits)


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + parse_mac(mac) * 16


def send_wol(mac: str, broadcasts: list[str], repeat: int = 3) -> int:
    """Paketi her yayın adresine ve porta `repeat` kez yollar; başarılı gönderim sayısını döner."""
    packet = magic_packet(mac)
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(repeat):
            for address in broadcasts:
                for port in WOL_PORTS:
                    try:
                        sock.sendto(packet, (address, port))
                        sent += 1
                    except OSError as exc:
                        log.warning("WoL gönderilemedi %s:%s (%s)", address, port, exc)
            time.sleep(0.2)
    return sent


# --- Ayarlar ------------------------------------------------------------------------------

def load_env(path: Path = ENV_PATH) -> dict:
    if not path.exists():
        sys.exit(f"{path.name} bulunamadı. uyandirici.env.example dosyasını kopyalayıp doldur.")
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("\"'")
    missing = [k for k in ("BOT_TOKEN", "ALLOWED_USER_IDS", "PC_MAC") if not values.get(k)]
    if missing:
        sys.exit(f"uyandirici.env içinde eksik: {', '.join(missing)}")
    parse_mac(values["PC_MAC"])  # erken doğrula
    return {
        "token": values["BOT_TOKEN"],
        "allowed": {int(x) for x in re.split(r"[,;\s]+", values["ALLOWED_USER_IDS"]) if x},
        "mac": values["PC_MAC"],
        "broadcasts": [b for b in re.split(r"[,;\s]+", values.get("BROADCAST", "")) if b]
        or ["255.255.255.255"],
        "max_age": int(values.get("MAX_COMMAND_AGE", "300")),
    }


# --- Telegram -----------------------------------------------------------------------------

class TelegramError(Exception):
    def __init__(self, code: int, description: str):
        super().__init__(f"Telegram {code}: {description}")
        self.code = code


class NetworkError(Exception):
    pass


def tg(token: str, method: str, http_timeout: float = 15, **params) -> object:
    request = urllib.request.Request(
        f"{API_BASE}/bot{token}/{method}",
        data=json.dumps({k: v for k, v in params.items() if v is not None}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=http_timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        if not body:
            raise TelegramError(exc.code, str(exc.reason)) from None
    except (urllib.error.URLError, OSError) as exc:  # token içeren URL'yi loglamamak için
        raise NetworkError(type(exc).__name__ + ": " + str(getattr(exc, "reason", exc))) from None
    data = json.loads(body)
    if not data.get("ok"):
        raise TelegramError(data.get("error_code", 0), data.get("description", ""))
    return data["result"]


def parse_command(text: str) -> str | None:
    text = (text or "").strip()
    if text in BUTTONS:
        return BUTTONS[text]
    if not text.startswith("/") or len(text) < 2:
        return None
    return text[1:].split()[0].split("@")[0].lower()


class Waker:
    def __init__(self, cfg: dict, send_wol_fn=send_wol, clock=time.time):
        self.cfg = cfg
        self.send_wol = send_wol_fn
        self.clock = clock
        self.offset = None
        self.started = clock()
        self.last_wake_at: float | None = None

    def reply(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        try:
            tg(self.cfg["token"], "sendMessage", chat_id=chat_id, text=text,
               parse_mode="HTML", reply_markup=markup)
        except (NetworkError, TelegramError) as exc:
            log.warning("Mesaj gönderilemedi: %s", exc)

    def handle(self, update: dict) -> None:
        msg = update.get("message") or {}
        user, chat = msg.get("from") or {}, msg.get("chat") or {}
        if user.get("id") not in self.cfg["allowed"] or chat.get("type") != "private":
            if msg:
                log.warning("Yetkisiz mesaj yok sayıldı (user_id=%s)", user.get("id"))
            return
        chat_id = chat["id"]
        command = parse_command(msg.get("text", ""))

        if command == "uyandir":
            age = self.clock() - msg.get("date", 0)
            if age > self.cfg["max_age"]:
                self.reply(chat_id, f"⏭️ Bu komut {int(age // 60)} dk önce gönderilmiş, uygulanmadı. Tekrar gönder.")
                return
            sent = self.send_wol(self.cfg["mac"], self.cfg["broadcasts"])
            self.last_wake_at = self.clock()
            if sent:
                log.info("WoL paketi gönderildi (%d)", sent)
                self.reply(chat_id, "☀️ Uyandırma paketi gönderildi.\n"
                                    "PC uyanınca <b>PC Remote</b> botundan ✅ mesajı gelir (genelde 10-60 sn).")
            else:
                self.reply(chat_id, "⚠️ Paket gönderilemedi. Telefon Wi-Fi'a bağlı mı?")
        elif command == "durum":
            up = int(self.clock() - self.started)
            text = f"📶 Uyandırıcı çalışıyor ({up // 3600} sa {up % 3600 // 60} dk)."
            if self.last_wake_at:
                text += f"\nSon uyandırma: {time.strftime('%d.%m %H:%M', time.localtime(self.last_wake_at))}"
            self.reply(chat_id, text)
        else:
            self.reply(chat_id, HELP_TEXT, KEYBOARD)

    def poll_once(self) -> None:
        updates = tg(self.cfg["token"], "getUpdates", http_timeout=45, offset=self.offset,
                     timeout=30, limit=100, allowed_updates=["message"])
        for update in updates:
            self.offset = update["update_id"] + 1
            try:
                self.handle(update)
            except Exception:
                log.exception("Güncelleme işlenemedi")

    def run_forever(self) -> None:
        backoff = 1.0
        log.info("Uyandırıcı çalışıyor.")
        while True:
            try:
                self.poll_once()
                backoff = 1.0
            except NetworkError as exc:
                log.info("Ağ hatası (%s); %.0f sn sonra tekrar.", exc, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
            except TelegramError as exc:
                log.error("%s", exc)
                time.sleep(300 if exc.code == 401 else 15)


def setup_logging() -> None:
    handlers: list[logging.Handler] = [
        RotatingFileHandler(HERE / "uyandirici.log", maxBytes=500_000, backupCount=2, encoding="utf-8")
    ]
    if sys.stderr is not None and sys.stderr.isatty():
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def acquire_single_instance(port: int = 47391) -> socket.socket | None:
    """İki kopya aynı token'la çalışırsa Telegram 409 verir. Yerel bir portu kilit olarak kullan."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        return None
    return sock  # işlem bitene kadar açık kalmalı


def main(argv: list[str]) -> int:
    cfg = load_env()
    if argv[1:2] == ["test"]:
        print(f"{send_wol(cfg['mac'], cfg['broadcasts'])} paket gönderildi -> {cfg['mac']}")
        return 0
    lock = acquire_single_instance()
    if lock is None:
        print("Uyandırıcı zaten çalışıyor.")
        time.sleep(60)  # boot döngüsü boşuna hızlı dönmesin
        return 0
    setup_logging()
    try:
        tg(cfg["token"], "setMyCommands", commands=[
            {"command": "uyandir", "description": "PC'yi uyandır"},
            {"command": "durum", "description": "Uyandırıcı çalışıyor mu"},
        ])
    except (NetworkError, TelegramError) as exc:
        log.warning("Komut listesi ayarlanamadı: %s", exc)
    Waker(cfg).run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
