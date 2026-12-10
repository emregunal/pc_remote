"""Telegram komutlarını alıp güç işlemlerine çeviren ana döngü."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .config import Config, format_quiet_hours
from .power import ES_AWAYMODE_REQUIRED, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED
from .system_info import format_duration
from .telegram import NetworkError, TelegramClient, TelegramError

log = logging.getLogger(__name__)

# Son klavye/fare hareketi bundan yeniyse biri PC'yi kullanıyor olabilir -> uyutmadan önce sor.
ACTIVE_USER_IDLE_S = 120

# Otomatik uyku: uyumadan bu kadar önce Telegram'dan haber verilir.
IDLE_WARN_BEFORE_S = 5 * 60
# Ana döngünün iki turu arasında bundan uzun süre geçtiyse arada uyunmuştur.
LOOP_GAP_S = 120
# Başka bir program bunlardan birini istiyorsa (film, sunum, indirme...) PC kullanılıyor sayılır.
IN_USE_FLAGS = ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED | ES_AWAYMODE_REQUIRED

COMMANDS: list[tuple[str, str]] = [
    ("uyandir", "Uyandır / açık kalsın"),
    ("uyku", "Bilgisayarı uyut"),
    ("durum", "Durum bilgisi"),
    ("kilitle", "Ekranı kilitle"),
    ("hazirda", "Hazırda beklet"),
    ("kapat", "Bilgisayarı kapat"),
    ("yeniden", "Yeniden başlat"),
    ("iptal", "Bekleyen kapatmayı iptal et"),
    ("menu", "Butonları göster"),
]

BUTTONS: dict[str, str] = {
    "☀️ Uyandır": "uyandir",
    "😴 Uyku": "uyku",
    "📊 Durum": "durum",
    "🔒 Kilitle": "kilitle",
    "🛌 Hazırda Beklet": "hazirda",
    "⏻ Kapat": "kapat",
    "🔄 Yeniden Başlat": "yeniden",
}

KEYBOARD = {
    "keyboard": [
        [{"text": "☀️ Uyandır"}, {"text": "😴 Uyku"}],
        [{"text": "📊 Durum"}, {"text": "🔒 Kilitle"}],
        [{"text": "🛌 Hazırda Beklet"}, {"text": "⏻ Kapat"}],
        [{"text": "🔄 Yeniden Başlat"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}

LABELS = {
    "uyku": "uyku",
    "hazirda": "hazırda bekletme",
    "kapat": "kapatma",
    "yeniden": "yeniden başlatma",
}

# Bu komutlar eski bir mesajdan geliyorsa (ör. PC kapalıyken birikmişse) uygulanmaz.
# /uyandir bilerek yok: nöbet modunda saatlerce bekleyip sonra işlenmesi normal.
POWER_COMMANDS = frozenset(LABELS) | {"kilitle"}


class Power(Protocol):
    def sleep(self) -> None: ...
    def hibernate(self) -> None: ...
    def lock(self) -> None: ...
    def shutdown(self, delay_s: int) -> None: ...
    def restart(self, delay_s: int) -> None: ...
    def cancel_shutdown(self) -> bool: ...
    def keep_awake(self, on: bool) -> None: ...
    def awake_requests(self, release_own: bool = False) -> int: ...


@dataclass
class PowerAction:
    """Telegram'a 'alındı' onayı gittikten sonra çalıştırılacak güç işlemi."""

    name: str
    chat_id: int
    run: Callable[[], None]


def parse_command(text: str) -> str | None:
    text = (text or "").strip()
    if text in BUTTONS:
        return BUTTONS[text]
    if not text.startswith("/"):
        return None
    word = text[1:].split(maxsplit=1)[0] if len(text) > 1 else ""
    return word.split("@", 1)[0].lower() or None


def confirm_markup(command: str) -> dict:
    return {
        "inline_keyboard": [[
            {"text": "✅ Evet", "callback_data": f"ok:{command}"},
            {"text": "✖️ Vazgeç", "callback_data": "no"},
        ]]
    }


class Bot:
    def __init__(
        self,
        config: Config,
        client: TelegramClient,
        power: Power,
        *,
        status_fn: Callable[[], str],
        idle_fn: Callable[[], float | None],
        clock: Callable[[], float] = time.time,
        pause: Callable[[float], None] = time.sleep,
    ):
        self.cfg = config
        self.client = client
        self.power = power
        self.status_fn = status_fn
        self.idle_fn = idle_fn
        self.clock = clock
        self.pause = pause
        self.offset: int | None = None
        self._used_confirmations: set[tuple[int, int]] = set()

        # Nöbet modu ile paylaşılan durum (bkz. patrol.py). `lock` ile korunur.
        self.lock = threading.Lock()
        self.stay_awake = False             # /uyandir geldi: /uyku gelene kadar açık kal
        self.patrol_check_active = False    # şu an nöbet kontrolü için kısa süreliğine uyanığız
        self.last_poll_started_at = 0.0     # en son BAŞARIYLA biten getUpdates'in başlama anı
        # Oturum açılmadan (giriş ekranında) çalışıyor: kilitlenecek bir oturum yok.
        self.session_less = False
        self.before_sleep: Callable[[], None] = lambda: None
        self.before_hibernate: Callable[[], None] = lambda: None

        # Otomatik uyku (yalnızca ana döngü iş parçacığında kullanılır).
        self.last_activity_at = clock()     # en son biri ya da bir program PC'yi kullandığında
        self._idle_warned = False
        self._last_idle_check = clock()

    @property
    def patrol_minutes(self) -> int:
        return self.cfg.patrol_interval_s // 60

    @property
    def idle_sleep_minutes(self) -> int:
        return self.cfg.idle_sleep_s // 60

    def _quiet_note(self) -> str:
        quiet = self.cfg.patrol_quiet_hours
        if not quiet:
            return ""
        return f" {format_quiet_hours(quiet)} arası bakmam, o saatlerde gelen istek {quiet[1]:02d}:00'da işlenir."

    def _after_sleep_note(self) -> str:
        if not self.patrol_minutes:
            return ""
        return (
            f" Her {self.patrol_minutes} dk'da bir kısa süre uyanıp mesajlarına bakacağım. "
            f"☀️ Uyandır dersen en geç {self.patrol_minutes} dk içinde açılırım."
            + self._quiet_note()
        )

    # --- Döngü ------------------------------------------------------------------------

    def run_forever(self, stop: threading.Event) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                self.check_idle_sleep()
            except Exception:
                log.exception("Otomatik uyku kontrolü başarısız")
            try:
                self.poll_once()
                backoff = 1.0
            except NetworkError as exc:
                # Uykudan dönüşte ağ birkaç saniye yok; sessizce tekrar dene.
                log.info("Ağ hatası (%s); %.0f sn sonra tekrar.", exc, backoff)
                stop.wait(backoff)
                backoff = min(backoff * 2, 30)
            except TelegramError as exc:
                if exc.code == 409:
                    log.warning("Aynı token ile başka bir kopya çalışıyor (409). Bekleniyor.")
                    stop.wait(15)
                elif exc.code == 401:
                    log.error("BOT_TOKEN geçersiz (401). .env dosyasını kontrol et.")
                    stop.wait(300)
                else:
                    log.error("Telegram hatası: %s", exc)
                    stop.wait(10)
            except Exception:
                log.exception("Beklenmeyen hata")
                stop.wait(10)

    def poll_once(self, timeout_s: int = 30) -> None:
        started = self.clock()
        updates = self.client.get_updates(self.offset, timeout_s=timeout_s)
        for update in updates:
            self.offset = update["update_id"] + 1
            action = self._safe_handle(update)
            if action is not None:
                self._run_power_action(action)
                # Partinin kalanı henüz onaylanmadı; bir sonraki istekte tekrar gelir.
                return
        # Nöbet kontrolü bunu bekler: "uyandıktan sonra bekleyen mesajların hepsi işlendi".
        self.last_poll_started_at = started

    def _run_power_action(self, action: PowerAction) -> None:
        # Önce Telegram'a "buraya kadar işlendi" de. Yoksa PC uyanınca aynı /uyku
        # tekrar gelir ve bilgisayar hemen yeniden uyur.
        if not self._confirm_offset():
            log.error("Offset onaylanamadı, %s güvenlik için uygulanmadı.", action.name)
            self._send(action.chat_id, f"⚠️ Bağlantı sorunu, {LABELS.get(action.name, action.name)} uygulanmadı. Tekrar dene.")
            return
        self.pause(1.0)
        log.info("Güç işlemi: %s", action.name)
        try:
            action.run()
        except Exception as exc:
            log.exception("Güç işlemi başarısız: %s", action.name)
            self._send(action.chat_id, f"⚠️ İşlem başarısız: {exc}")

    def confirm_processed(self) -> None:
        """Kapanmadan önce işlenen mesajları Telegram'a onaylar. Yoksa görevi devralan kopya
        aynı mesajları bir kez daha alır."""
        if self.offset is not None:
            self._confirm_offset()

    def _confirm_offset(self) -> bool:
        for attempt in range(3):
            try:
                self.client.get_updates(self.offset, timeout_s=0, limit=1)
                return True
            except (NetworkError, TelegramError) as exc:
                log.warning("Offset onayı denemesi %d başarısız: %s", attempt + 1, exc)
                self.pause(1.0)
        return False

    # --- Açık kalma -------------------------------------------------------------------

    def _set_stay_awake(self, on: bool) -> None:
        # keep_awake iş parçacığına bağlıdır; hep ana döngü iş parçacığından çağrılır.
        with self.lock:
            self.stay_awake = on
            self.power.keep_awake(on)

    # --- Otomatik uyku ----------------------------------------------------------------------

    def unused_for(self) -> float:
        """Kimsenin kullanmadığı süre (sn). Sayacı sıfırlayanlar: klavye/fare, ☀️ Uyandır,
        uykudan dönüş, ekranı ya da sistemi açık tutmak isteyen başka bir program."""
        now = self.clock()
        last = self.last_activity_at
        idle = self.idle_fn()
        if idle is not None:
            last = max(last, now - idle)
        return max(0.0, now - last)

    def check_idle_sleep(self) -> None:
        """Ana döngüden çağrılır (keep_awake isteği o iş parçacığına bağlı). PC uzun süredir
        kullanılmıyorsa önce Telegram'dan haber verir, süre dolunca uyutur."""
        now = self.clock()
        if now - self._last_idle_check > LOOP_GAP_S:
            self.last_activity_at = max(self.last_activity_at, now)  # arada uyunup uyanıldı
        self._last_idle_check = now
        limit = self.cfg.idle_sleep_s
        if not limit or self.patrol_check_active:
            return  # nöbet kontrolü PC'yi kendisi uyutur ya da açık bırakır

        if self.power.awake_requests(release_own=self.stay_awake) & IN_USE_FLAGS:
            self.last_activity_at = now
        unused = self.unused_for()

        if unused < limit - IDLE_WARN_BEFORE_S:
            self._idle_warned = False
            return
        if not self._idle_warned:
            self._idle_warned = True
            log.info("Otomatik uyku: %s kullanılmadı, uyarı gönderiliyor.", format_duration(unused))
            self.notify_owners(
                f"⏳ Bilgisayar {format_duration(unused)} boyunca kullanılmadı, "
                f"{format_duration(max(60, limit - unused))} sonra uykuya geçecek. "
                "Açık kalsın istiyorsan ☀️ Uyandır'a bas."
            )
            return
        if unused < limit:
            return

        log.info("Otomatik uyku: %s kullanılmadı. Güç işlemi: uyku", format_duration(unused))
        self.notify_owners(
            f"😴 {format_duration(unused)} boyunca kimse kullanmadığı için uykuya geçiyorum."
            + self._after_sleep_note()
        )
        self._set_stay_awake(False)
        try:
            self.before_sleep()
            self.power.sleep()
        except Exception as exc:
            log.exception("Otomatik uyku başarısız")
            self.notify_owners(f"⚠️ Uykuya geçemedim: {exc}")
        finally:
            # Uyanınca (ya da hata olduysa) sayaç baştan başlar; her turda yeniden denenmez.
            self.last_activity_at = self._last_idle_check = self.clock()
            self._idle_warned = False

    # --- Güncelleme işleme ------------------------------------------------------------------

    def _safe_handle(self, update: dict) -> PowerAction | None:
        try:
            return self.handle_update(update)
        except Exception:
            log.exception("Güncelleme işlenemedi (id=%s)", update.get("update_id"))
            return None

    def handle_update(self, update: dict) -> PowerAction | None:
        if "message" in update:
            return self._on_message(update["message"])
        if "callback_query" in update:
            return self._on_callback(update["callback_query"])
        return None

    def _authorized(self, user: dict | None, chat: dict) -> bool:
        return (
            user is not None
            and user.get("id") in self.cfg.allowed_user_ids
            and chat.get("type") == "private"
        )

    def _on_message(self, msg: dict) -> PowerAction | None:
        user, chat = msg.get("from"), msg.get("chat", {})
        if not self._authorized(user, chat):
            log.warning("Yetkisiz mesaj yok sayıldı (user_id=%s)", user and user.get("id"))
            return None
        chat_id = chat["id"]
        command = parse_command(msg.get("text", ""))
        if command is None:
            self._send(chat_id, "Anlamadım. Butonları kullan ya da /yardim yaz.", KEYBOARD)
            return None

        age = self.clock() - msg.get("date", 0)
        if command in POWER_COMMANDS and age > self.cfg.max_command_age_s:
            self._send(
                chat_id,
                f"⏭️ /{command} {format_duration(age)} önce gönderilmiş, güvenlik için uygulanmadı. "
                "Hâlâ istiyorsan tekrar gönder.",
            )
            return None
        return self._dispatch(command, chat_id)

    def help_text(self) -> str:
        idle_min = self.idle_sleep_minutes
        if self.patrol_minutes:
            wake = f"☀️ /uyandir — PC uyuyorsa en geç {self.patrol_minutes} dk içinde açılır"
            wake += f", {idle_min} dk kimse kullanmazsa yine uyur\n" if idle_min else " ve sen /uyku diyene kadar açık kalır\n"
            quiet = self.cfg.patrol_quiet_hours
            if quiet:
                wake += f"   ({format_quiet_hours(quiet)} arası gelen istek {quiet[1]:02d}:00'da işlenir)\n"
        elif idle_min:
            wake = f"☀️ /uyandir — {idle_min} dk daha açık kalsın\n"
        else:
            wake = "☀️ /uyandir — /uyku diyene kadar açık kalsın\n"
        auto = (
            f"\n\n💤 {idle_min} dk kimse kullanmazsa (klavye/fare yok, film/indirme yok) kendiliğinden "
            "uyur, 5 dk önce haber verir."
            if idle_min else ""
        )
        return (
            "🖥️ <b>PC Remote</b>\n\n"
            + wake
            + "😴 /uyku — uyut\n"
            "📊 /durum — açık mı, ne durumda\n"
            "🔒 /kilitle — ekranı kilitle\n"
            "🛌 /hazirda — hazırda beklet (kendi kendine uyanmaz)\n"
            "⏻ /kapat — kapat (onay ister)\n"
            "🔄 /yeniden — yeniden başlat (onay ister)\n"
            "↩️ /iptal — bekleyen kapatmayı durdur"
            + auto
        )

    def _dispatch(self, command: str, chat_id: int) -> PowerAction | None:
        if command in ("start", "menu", "yardim", "help"):
            self._send(chat_id, self.help_text(), KEYBOARD)
        elif command == "durum":
            self._send(chat_id, self._status())
        elif command == "uyandir":
            was_patrol = self.patrol_check_active
            self._set_stay_awake(True)
            self.last_activity_at = self.clock()  # otomatik uyku sayacı baştan başlar
            self._idle_warned = False
            idle_min = self.idle_sleep_minutes
            if was_patrol and idle_min:
                text = f"☀️ Uyandım! {idle_min} dk kimse kullanmazsa kendiliğinden uyurum. Daha önce uyutmak için /uyku."
            elif was_patrol:
                text = "☀️ Uyandım! Sen /uyku diyene kadar açık kalacağım."
            elif idle_min:
                text = f"☀️ Bilgisayar açık. {idle_min} dk kimse kullanmazsa kendiliğinden uyur. Daha önce uyutmak için /uyku."
            else:
                text = "☀️ Bilgisayar açık. Sen /uyku diyene kadar uyumayacak."
            self._send(chat_id, text)
        elif command == "iptal":
            cancelled = self.power.cancel_shutdown()
            self._send(chat_id, "↩️ Kapatma iptal edildi." if cancelled else "Bekleyen bir kapatma yok.")
        elif command == "kilitle":
            if self.session_less:
                self._send(chat_id, "🔒 Oturum açık değil, bilgisayar zaten giriş ekranında.")
                return None
            try:
                self.power.lock()
            except Exception as exc:
                log.exception("Kilitleme başarısız")
                self._send(chat_id, f"⚠️ Kilitlenemedi: {exc}")
            else:
                self._send(chat_id, "🔒 Ekran kilitlendi.")
        elif command in ("uyku", "hazirda"):
            idle = self.idle_fn()
            if idle is not None and idle < ACTIVE_USER_IDLE_S:
                self._send(
                    chat_id,
                    f"⚠️ Bilgisayarda {format_duration(idle)} önce klavye/fare kullanılmış, "
                    f"biri başında olabilir. Yine de {LABELS[command]} yapılsın mı?",
                    confirm_markup(command),
                )
                return None
            return self._start_power(command, chat_id)
        elif command in ("kapat", "yeniden"):
            self._send(
                chat_id,
                f"Emin misin? <b>{LABELS[command].capitalize()}</b> yapılacak. "
                "Kaydedilmemiş işler kaybolabilir.",
                confirm_markup(command),
            )
        else:
            self._send(chat_id, "Bilinmeyen komut. /yardim yaz.", KEYBOARD)
        return None

    def _status(self) -> str:
        text = self.status_fn()
        if self.patrol_check_active:
            text += (
                "\n\n⏰ Nöbet kontrolü için kısa süreliğine uyandım, birazdan tekrar uyuyacağım. "
                "Açık kalmamı istiyorsan ☀️ Uyandır'a bas."
            )
        elif self.cfg.idle_sleep_s:
            left = max(0.0, self.cfg.idle_sleep_s - self.unused_for())
            text += f"\n\n💤 Kimse kullanmazsa {format_duration(left)} sonra uyuyacak."
        elif self.stay_awake:
            text += "\n\n☀️ /uyku diyene kadar açık kalacak."
        return text

    def _on_callback(self, cq: dict) -> PowerAction | None:
        msg = cq.get("message") or {}
        chat = msg.get("chat", {})
        if not self._authorized(cq.get("from"), chat):
            log.warning("Yetkisiz buton yok sayıldı (user_id=%s)", (cq.get("from") or {}).get("id"))
            return None
        self._answer(cq["id"])
        chat_id, message_id = chat["id"], msg.get("message_id")
        data = cq.get("data", "")

        if data == "no":
            self._edit(chat_id, message_id, "✖️ Vazgeçildi.")
            return None
        command = data[3:] if data.startswith("ok:") else ""
        if command not in LABELS:
            return None
        key = (chat_id, message_id)
        if key in self._used_confirmations:
            return None
        if self.clock() - msg.get("date", 0) > self.cfg.max_command_age_s:
            self._edit(chat_id, message_id, "⌛ Bu onayın süresi doldu. Komutu tekrar gönder.")
            return None
        self._used_confirmations.add(key)
        self._edit(chat_id, message_id, f"✅ Onaylandı: {LABELS[command]}")
        return self._start_power(command, chat_id)

    def _start_power(self, command: str, chat_id: int) -> PowerAction:
        delay = self.cfg.shutdown_delay_s
        when = f"{delay} sn içinde" if delay else "hemen"

        if command == "uyku":
            text = "😴 Uykuya geçiyor." + self._after_sleep_note()

            def run() -> None:
                self._set_stay_awake(False)
                self.before_sleep()
                self.power.sleep()
        elif command == "hazirda":
            text = "🛌 Hazırda bekletmeye geçiyor. Bu modda kendi kendine uyanmaz; açmak için başına gitmek gerekir."

            def run() -> None:
                self._set_stay_awake(False)
                self.before_hibernate()
                self.power.hibernate()
        elif command == "kapat":
            text = f"⏻ {when} kapanıyor. Vazgeçersen /iptal."

            def run() -> None:
                self.power.shutdown(delay)
        elif command == "yeniden":
            text = f"🔄 {when} yeniden başlıyor. Vazgeçersen /iptal."

            def run() -> None:
                self.power.restart(delay)
        else:
            raise ValueError(command)
        self._send(chat_id, text)
        return PowerAction(command, chat_id, run)

    # --- Gönderim yardımcıları (hata olursa döngüyü düşürmez) ---------------------------------

    def _send(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        try:
            self.client.send_message(chat_id, text, markup)
        except (NetworkError, TelegramError) as exc:
            log.warning("Mesaj gönderilemedi: %s", exc)

    def _edit(self, chat_id: int, message_id: int | None, text: str) -> None:
        if message_id is None:
            return
        try:
            self.client.edit_message_text(chat_id, message_id, text)
        except (NetworkError, TelegramError) as exc:
            log.warning("Mesaj düzenlenemedi: %s", exc)

    def _answer(self, callback_query_id: str) -> None:
        try:
            self.client.answer_callback_query(callback_query_id)
        except (NetworkError, TelegramError) as exc:
            log.debug("Buton yanıtlanamadı: %s", exc)

    def notify_owners(self, text: str) -> bool:
        """Tüm yetkili kullanıcılara mesaj gönderir; en az biri başarılıysa True."""
        ok = False
        for user_id in self.cfg.allowed_user_ids:
            try:
                self.client.send_message(user_id, text)
                ok = True
            except (NetworkError, TelegramError) as exc:
                log.warning("Bildirim gönderilemedi (%s): %s", user_id, exc)
        return ok


class ResumeWatcher:
    """Duvar saatindeki ani sıçramadan uykudan/hazırda beklemeden dönüşü yakalar.

    Algılama ve işleme ayrı iş parçacıklarında: işleme (ağ bekleme, nöbet kontrolü,
    PC'yi tekrar uyutma) uzun sürse ya da kendisi uyku başlatsa bile sonraki uyanış kaçmaz.
    """

    def __init__(
        self,
        on_resume: Callable[[float], None],
        stop: threading.Event,
        interval_s: float = 5.0,
        gap_s: float = 30.0,
        clock: Callable[[], float] = time.time,
    ):
        self.on_resume = on_resume
        self.stop = stop
        self.interval_s = interval_s
        self.gap_s = gap_s
        self.clock = clock
        self.pending = threading.Event()
        self.last_gap = 0.0

    def start(self) -> None:
        threading.Thread(target=self.detect_loop, name="resume-detect", daemon=True).start()
        threading.Thread(target=self.work_loop, name="resume-work", daemon=True).start()

    def detect_loop(self) -> None:
        last = self.clock()
        while not self.stop.wait(self.interval_s):
            now = self.clock()
            gap, last = now - last, now
            if gap > self.gap_s:
                self.last_gap = gap
                self.pending.set()

    def work_loop(self) -> None:
        while not self.stop.is_set():
            if not self.pending.wait(1.0):
                continue
            self.pending.clear()
            try:
                self.on_resume(self.last_gap)
            except Exception:
                log.exception("Uyanma işlenemedi")
