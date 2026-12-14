"""Kullanım:
    python -m pc_remote            botu çalıştır (oturum açılınca arka plan görevi bunu çağırır)
    python -m pc_remote oturumsuz  oturum açık değilken çalış (bilgisayar açılınca görev çağırır)
    python -m pc_remote eslestir   Telegram hesabını bota bağla (bir kez)

Neden iki kopya: Windows Update gece PC'yi uyandırıp yeniden başlatınca kimse oturum açmaz.
Yalnızca oturumda çalışan bot o zaman hiç başlamaz ve uzaktan komutlar boşa gider. Oturumsuz
kopya bilgisayar açılır açılmaz başlar; kullanıcı oturum açınca kapanıp işi oturumdaki kopyaya
bırakır (kilitleme ve klavye/fare takibi yalnızca oturumun içinden yapılabilir).
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import secrets
import sys
import threading
import time
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from typing import Callable

import psutil

from . import media, power, system_info
from .bot import COMMANDS, KEYBOARD, Bot, ResumeWatcher
from .config import LOG_DIR, ConfigError, add_allowed_user, format_quiet_hours, load_config
from .patrol import INTERRUPTED, SLEPT, STAY, USER, Patrol
from .system_info import format_duration
from .telegram import NetworkError, TelegramClient, TelegramError

log = logging.getLogger("pc_remote")

# Global: oturumsuz kopya (oturum 0) ile oturumdaki kopya aynı kilidi görsün.
MUTEX_NAME = "Global\\PcRemoteTelegramBot"
WAIT_OBJECT_0 = 0x0
WAIT_ABANDONED = 0x80  # kilidi tutan işlem kapandı: kilit artık bizim

# Oturumdaki kopya, oturumsuz kopyanın işi bırakmasını bu kadar bekler (uzun sorgu ~30 sn sürer).
HANDOVER_WAIT_S = 180.0
# Oturum kapatılırken başlayan oturumsuz kopya, oturumun tamamen kapanmasını bu kadar bekler.
LOGOFF_WAIT_S = 60.0
SESSION_POLL_S = 5.0


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    file_handler = RotatingFileHandler(LOG_DIR / "pc_remote.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    if sys.stderr is not None:  # pythonw.exe altında konsol yok
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)


def acquire_single_instance(wait_s: float = 0.0, name: str = MUTEX_NAME):
    """Aynı anda iki kopya çalışırsa Telegram 409 verir; ikincisini başlatma.

    Kilit en fazla `wait_s` saniye beklenir. Alınırsa tutamaç döner: işlem bitene kadar açık
    kalmalı ve alan iş parçacığı yaşamalı (Windows kilidi iş parçacığına bağlar). Kilidi tutan
    işlem kapanınca kilit kendiliğinden boşalır. Alınamazsa None.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    deadline = time.monotonic() + wait_s
    while True:
        handle = kernel32.CreateMutexW(None, False, name)
        if handle:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if kernel32.WaitForSingleObject(handle, remaining_ms) in (WAIT_OBJECT_0, WAIT_ABANDONED):
                return handle
            kernel32.CloseHandle(handle)
            return None
        # Kilit açılamadı (ör. erişim izni yok): tutan işlem kapanınca yeniden oluşturulabilir.
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        time.sleep(min(2.0, left))


def wait_until(
    condition: Callable[[], bool],
    timeout_s: float,
    every_s: float = SESSION_POLL_S,
    clock: Callable[[], float] = time.monotonic,
    wait: Callable[[float], None] = time.sleep,
) -> bool:
    """`condition` doğru olana kadar bekler. Süre dolarsa False."""
    deadline = clock() + timeout_s
    while not condition():
        if clock() >= deadline:
            return False
        wait(every_s)
    return True


def stop_when_session_opens(
    stop: threading.Event,
    session_open: Callable[[], bool],
    every_s: float = SESSION_POLL_S,
) -> None:
    """Oturumsuz kopya: kullanıcı oturum açınca ana döngüyü durdurur. Oturumdaki kopya (görev)
    kilidi bekliyordur; bu kopya kapanınca işi o devralır."""
    while not stop.wait(every_s):
        if session_open():
            log.info("Oturum açıldı; bot oturumdaki kopyaya devrediliyor.")
            stop.set()
            return


def wait_for_network(client: TelegramClient, stop: threading.Event, max_wait_s: float = 120) -> bool:
    deadline = time.time() + max_wait_s
    delay = 2.0
    while not stop.is_set() and time.time() < deadline:
        try:
            client.get_me()
            return True
        except NetworkError:
            stop.wait(delay)
            delay = min(delay * 1.5, 15)
        except TelegramError:
            return True  # ağ var; token sorunu ana döngüde raporlanır
    return False


def take_lock(session_less: bool):
    """Tek kopya kilidini alır. Oturumdaki kopya, oturumsuz kopyanın işi bırakmasını bekler."""
    mutex = acquire_single_instance()
    if mutex is None:
        wait_s = LOGOFF_WAIT_S if session_less else HANDOVER_WAIT_S
        log.info("Başka bir kopya çalışıyor; kapanması bekleniyor (en fazla %d sn).", wait_s)
        mutex = acquire_single_instance(wait_s)
    return mutex


def run(session_less: bool = False) -> int:
    setup_logging()
    if session_less and not wait_until(lambda: not system_info.user_session_open(), LOGOFF_WAIT_S):
        # Oturum kapatılırken de başlatılır; oturum hâlâ açıksa iş oturumdaki kopyada.
        log.info("Oturum açık; oturumsuz kopyaya gerek yok, kapanıyor.")
        return 0
    mutex = take_lock(session_less)  # işlem bitene kadar tutulur
    if mutex is None:
        log.warning("PC Remote zaten çalışıyor; bu kopya kapanıyor.")
        return 0
    if session_less and system_info.user_session_open():
        log.info("Kilit beklenirken oturum açıldı; oturumsuz kopya kapanıyor.")
        return 0
    try:
        cfg = load_config()
    except ConfigError as exc:
        log.error("%s", exc)
        return 2
    if not cfg.allowed_user_ids:
        log.error("Henüz eşleştirilmiş kullanıcı yok. Önce: python -m pc_remote eslestir")
        return 2

    client = TelegramClient(cfg.bot_token)
    if session_less:
        # Oturum 0'da klavye/fare okunamaz. Kullanıcının oturum açması "başında biri var" demektir.
        def idle_fn() -> float | None:
            return 0.0 if system_info.user_session_open() else None

        def status_fn() -> str:
            return system_info.status_text(session_open=False)
    else:
        idle_fn, status_fn = system_info.idle_seconds, system_info.status_text
    bot = Bot(cfg, client, power, status_fn=status_fn, idle_fn=idle_fn, media=media)
    bot.session_less = session_less
    stop = threading.Event()

    patrol = Patrol(bot, power, power.WakeTimer(), interval_s=cfg.patrol_interval_s,
                    idle_fn=idle_fn, quiet_hours=cfg.patrol_quiet_hours)
    bot.before_sleep = patrol.arm
    bot.before_hibernate = patrol.disarm
    warnings: list[str] = []
    if patrol.enabled:
        if system_info.wake_timers_allowed() is False:
            warnings.append("⚠️ Güç planında uyandırma zamanlayıcıları kapalı; nöbet modu PC'yi uyandıramaz. "
                            "Denetim Masası → Güç Seçenekleri → Uyku → 'Uyandırma zamanlayıcılarına izin ver'.")
        try:
            patrol.arm()
        except power.PowerError as exc:
            log.error("Nöbet zamanlayıcısı kurulamadı: %s", exc)
            warnings.append(f"⚠️ Nöbet modu çalışmıyor: {exc}")
        threading.Thread(target=patrol.rearm_loop, args=(stop,), name="patrol-rearm", daemon=True).start()

    def on_resume(gap_s: float) -> None:
        log.info("Uykudan dönüş algılandı (~%s).", format_duration(gap_s))
        outcome = patrol.handle_resume()
        if outcome in (SLEPT, STAY, INTERRUPTED):
            return  # nöbet kontrolü kendi işini yaptı (/uyandir cevabını bot zaten verdi)
        if not wait_for_network(client, stop):
            log.warning("Uyanma sonrası ağ gelmedi; bildirim atlandı.")
            return
        text = f"☀️ PC uyandı (yaklaşık {format_duration(gap_s)} uyudu)."
        if outcome == USER:
            text += "\nBilgisayarın başında biri var."
        else:
            source = system_info.last_wake_source()
            if source:
                text += f"\nUyandıran: {source}"
        bot.notify_owners(text)

    ResumeWatcher(on_resume, stop).start()

    if wait_for_network(client, stop):
        try:
            client.set_my_commands(COMMANDS)
        except (NetworkError, TelegramError) as exc:
            log.warning("Komut listesi ayarlanamadı: %s", exc)
        uptime = time.time() - psutil.boot_time()
        if uptime < 600:
            text = f"🟢 Bilgisayar açıldı ({format_duration(uptime)} önce)."
        else:
            text = "🟢 PC Remote başladı."
        if patrol.enabled:
            text += f"\nNöbet modu: uyurken her {cfg.patrol_interval_s // 60} dk'da bir mesajlarına bakar."
            if cfg.patrol_quiet_hours:
                text += f" {format_quiet_hours(cfg.patrol_quiet_hours)} arası bakmaz."
        if cfg.idle_sleep_s:
            text += f"\nOtomatik uyku: {cfg.idle_sleep_s // 60} dk kimse kullanmazsa uyur."
        if session_less:
            text += "\n\n👤 Oturum açık değil (giriş ekranında). Komutların yine çalışır."
        # Klavye de gitsin: yeni eklenen butonlar (ör. 🎬 Video) telefonda kendiliğinden görünür.
        bot.notify_owners("\n\n".join([text, *warnings]), KEYBOARD)

    if patrol.enabled and time.time() - psutil.boot_time() < 900:
        # Gece kendiliğinden açıldıysa (Windows Update vb.) ve kimse kullanmazsa tekrar uyut.
        threading.Thread(target=patrol.sleep_if_unattended_boot, name="boot-guard", daemon=True).start()

    if session_less:
        threading.Thread(target=stop_when_session_opens, args=(stop, system_info.user_session_open),
                         name="session-watch", daemon=True).start()
        log.info("PC Remote çalışıyor (oturum açık değil).")
    else:
        log.info("PC Remote çalışıyor.")
    try:
        bot.run_forever(stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    if session_less:
        bot.confirm_processed()  # devralan kopya aynı mesajları tekrar işlemesin
    return 0


def pair() -> int:
    """Konsolda kod gösterir; Telegram'dan o kodu gönderen hesabı yetkili yapar."""
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"HATA: {exc}")
        return 2
    client = TelegramClient(cfg.bot_token)
    try:
        me = client.get_me()
        pending = client.get_updates(None, timeout_s=0)
    except TelegramError as exc:
        if exc.code == 409:
            print("HATA: Bot arka planda çalışıyor. Önce durdur: scripts\\gorev_kaldir.ps1")
        else:
            print(f"HATA: {exc}")
        return 2
    except NetworkError as exc:
        print(f"HATA: Telegram'a bağlanılamadı ({exc}).")
        return 2

    # Eşleştirmeden önce birikmiş eski mesajları atla.
    offset = pending[-1]["update_id"] + 1 if pending else None
    code = f"{secrets.randbelow(1_000_000):06d}"
    print()
    print(f"  1) Telefonda şu bağlantıyı aç ve BAŞLAT'a bas:  https://t.me/{me['username']}?start={code}")
    print(f"     (ya da @{me['username']} botuna şunu yaz:  /start {code} )")
    print("  2) 10 dakika içinde yapılmazsa kod geçersiz olur.")
    print()

    deadline = time.time() + 600
    while time.time() < deadline:
        try:
            updates = client.get_updates(offset, timeout_s=25)
        except NetworkError:
            time.sleep(3)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            msg = update.get("message") or {}
            if (msg.get("chat") or {}).get("type") != "private":
                continue
            if msg.get("text", "").strip() not in (f"/start {code}", code):
                continue
            user = msg["from"]
            add_allowed_user(user["id"])
            client.get_updates(offset, timeout_s=0, limit=1)  # mesajı "işlendi" olarak onayla
            client.send_message(
                msg["chat"]["id"],
                "✅ Eşleştirildi! Bu bilgisayarı artık buradan yönetebilirsin. /yardim",
                KEYBOARD,
            )
            print(f"  ✅ Eşleştirildi: {user.get('first_name', '')} (Telegram id {user['id']}). .env güncellendi.")
            print("  Sıradaki adım (arka planda otomatik başlasın):  .\\scripts\\gorev_kur.ps1")
            return 0
    print("  Süre doldu, eşleştirme yapılmadı. Komutu tekrar çalıştır.")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pc_remote", description="Telegram ile PC uzaktan kumanda")
    parser.add_argument("komut", nargs="?", default="calistir", choices=["calistir", "oturumsuz", "eslestir"])
    args = parser.parse_args(argv)
    if sys.stdout is not None:
        sys.stdout.reconfigure(errors="replace")  # eski konsollarda emoji yüzünden çökmesin
    if args.komut == "eslestir":
        return pair()
    return run(session_less=args.komut == "oturumsuz")


if __name__ == "__main__":
    sys.exit(main())
