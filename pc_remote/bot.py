"""Telegram komutlarını alıp güç işlemlerine çeviren ana döngü."""

from __future__ import annotations

import html
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Protocol

from . import video
from .config import Config, format_quiet_hours
from .power import ES_AWAYMODE_REQUIRED, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED
from .system_info import format_duration
from .telegram import NetworkError, TelegramClient, TelegramError
from .video import Media

log = logging.getLogger(__name__)

# Son klavye/fare hareketi bundan yeniyse biri PC'yi kullanıyor olabilir -> uyutmadan önce sor.
ACTIVE_USER_IDLE_S = 120

# Otomatik uyku: uyumadan bu kadar önce Telegram'dan haber verilir.
IDLE_WARN_BEFORE_S = 5 * 60
# Ana döngünün iki turu arasında bundan uzun süre geçtiyse arada uyunmuştur.
LOOP_GAP_S = 120
# Başka bir program bunlardan birini istiyorsa (film, sunum, indirme...) PC kullanılıyor sayılır.
IN_USE_FLAGS = ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED | ES_AWAYMODE_REQUIRED
# Uyku/açılış sonrası ilk Telegram sorgusu bundan kısa sürede döndüyse gelenler birikmiş eski
# mesajlardır (uzun sorgu yeni mesaj gelene kadar bekler, birikmiş varsa hemen döner).
BACKLOG_RETURN_S = 2.0

COMMANDS: list[tuple[str, str]] = [
    ("uyandir", "Uyandır / açık kalsın"),
    ("uyku", "Bilgisayarı uyut (/uyku 30 = 30 dk sonra)"),
    ("video", "Video ve ses kumandası"),
    ("oynat", "Videoyu oynat"),
    ("durdur", "Videoyu durdur"),
    ("ses", "Ses düzeyi (/ses 40)"),
    ("sessiz", "Sesi kapat / geri aç"),
    ("ekran", "Ekran görüntüsü"),
    ("durum", "Durum bilgisi"),
    ("kilitle", "Ekranı kilitle"),
    ("hazirda", "Hazırda beklet"),
    ("kapat", "Bilgisayarı kapat"),
    ("yeniden", "Yeniden başlat"),
    ("iptal", "Bekleyen kapatmayı / uyku zamanlayıcısını iptal et"),
    ("menu", "Butonları göster"),
]

BUTTONS: dict[str, str] = {
    "☀️ Uyandır": "uyandir",
    "😴 Uyku": "uyku",
    "🎬 Video": "video",
    "📊 Durum": "durum",
    "🔒 Kilitle": "kilitle",
    "🛌 Hazırda Beklet": "hazirda",
    "⏻ Kapat": "kapat",
    "🔄 Yeniden Başlat": "yeniden",
}

KEYBOARD = {
    "keyboard": [
        [{"text": "☀️ Uyandır"}, {"text": "😴 Uyku"}],
        [{"text": "🎬 Video"}, {"text": "📊 Durum"}],
        [{"text": "🔒 Kilitle"}, {"text": "🛌 Hazırda Beklet"}],
        [{"text": "⏻ Kapat"}, {"text": "🔄 Yeniden Başlat"}],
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
# Video/ses komutları da: uyurken gönderilen "oynat" saatler sonra boş odada video başlatmasın.
MEDIA_COMMANDS = frozenset(video.TEXT_ACTIONS) | {"ses"}
TIME_SENSITIVE = POWER_COMMANDS | MEDIA_COMMANDS
# Oturum açılmadan (giriş ekranında) çalışmayan komutlar.
VIDEO_COMMANDS = MEDIA_COMMANDS | {"video", "ekran"}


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


def command_arg(text: str) -> str:
    """'/ses 40' -> '40'. Butonlarda ve argümansız komutlarda boş."""
    text = (text or "").strip()
    if not text.startswith("/"):
        return ""
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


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
        media: Media | None = None,
        clock: Callable[[], float] = time.time,
        pause: Callable[[float], None] = time.sleep,
    ):
        self.cfg = config
        self.client = client
        self.power = power
        self.media = media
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

        # Uyku zamanlayıcısı (/uyku 30, ⏲️ butonu): bu anda uyunur. Arada uyunursa iptal olur.
        self.sleep_timer_at: float | None = None
        # Sıradaki sorgu, uyku/açılış sırasında birikmiş eski butonları getirebilir.
        self._backlog = False
        # İşlenen parti birikmiş eski güncellemelerden mi? Video butonları o zaman uygulanmaz:
        # butonların gönderilme zamanı bilinmez, mesajlardaki gibi yaşa bakılamaz.
        self._backlog_batch = False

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
        self._backlog = True  # PC kapalıyken basılmış butonlar bekliyor olabilir
        while not stop.is_set():
            try:
                self.check_idle_sleep()
            except Exception:
                log.exception("Otomatik uyku kontrolü başarısız")
            try:
                self.check_sleep_timer()
            except Exception:
                log.exception("Uyku zamanlayıcısı kontrolü başarısız")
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
        self._backlog_batch = self._backlog and self.clock() - started < BACKLOG_RETURN_S
        self._backlog = False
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

    def _sleep_now(self, hibernate: bool = False) -> None:
        """Botun başlattığı her uyku buradan geçer (ana döngü iş parçacığı). Çağrı PC uyanınca döner."""
        self._set_stay_awake(False)
        self._pause_media()
        if hibernate:
            self.before_hibernate()
        else:
            self.before_sleep()
        try:
            (self.power.hibernate if hibernate else self.power.sleep)()
        finally:
            self._backlog = True  # uyurken basılan butonlar birikmiş olabilir

    def _pause_media(self) -> None:
        """Oynayan videoyu durdurur. Yoksa PC her uyandığında (nöbet kontrolü dahil) video
        kaldığı yerden sesli devam eder."""
        if self.media is None or self.session_less:
            return
        try:
            count = self.media.pause_all()
        except Exception as exc:
            log.warning("Uyumadan önce video durdurulamadı: %s", exc)
            return
        if count:
            log.info("Uyumadan önce %d oynatıcı durduruldu.", count)

    # --- Uyku zamanlayıcısı ---------------------------------------------------------------

    def set_sleep_timer(self, minutes: int) -> str:
        """minutes=0 zamanlayıcıyı kapatır. Sonuç metnini döner."""
        if minutes <= 0:
            had = self.sleep_timer_at is not None
            self.sleep_timer_at = None
            return "⏲️ Uyku zamanlayıcısı kapatıldı." if had else "Kurulu bir uyku zamanlayıcısı yok."
        now = self.clock()
        self.sleep_timer_at = now + minutes * 60
        log.info("Uyku zamanlayıcısı kuruldu: %d dk", minutes)
        return video.timer_line(self.sleep_timer_at, now) + ". Vazgeçersen /iptal."

    def check_sleep_timer(self) -> None:
        """Ana döngüden çağrılır. Zamanı gelince (biri PC'yi kullanmıyorsa) uyutur."""
        at = self.sleep_timer_at
        now = self.clock()
        if at is None or now < at:
            return
        self.sleep_timer_at = None
        if now - at > LOOP_GAP_S:
            # Zamanında bakılamadı (arada uyunmuş olabilir): saatler sonra uyutmak sürpriz olur.
            log.info("Uyku zamanlayıcısı %s gecikti, uygulanmadı.", format_duration(now - at))
            return
        if self.patrol_check_active:
            return
        idle = self.idle_fn()
        if idle is not None and idle < ACTIVE_USER_IDLE_S:
            log.info("Uyku zamanlayıcısı doldu ama PC kullanılıyor; uyutulmadı.")
            self.notify_owners("⏲️ Uyku zamanı geldi ama bilgisayar şu an kullanılıyor, uyutmadım.")
            return
        log.info("Uyku zamanlayıcısı doldu. Güç işlemi: uyku")
        self.notify_owners("⏲️ Uyku zamanlayıcısı doldu, uykuya geçiyorum." + self._after_sleep_note())
        try:
            self._sleep_now()
        except Exception as exc:
            log.exception("Zamanlayıcıyla uyku başarısız")
            self.notify_owners(f"⚠️ Uykuya geçemedim: {exc}")
        finally:
            self.last_activity_at = self._last_idle_check = self.clock()
            self._idle_warned = False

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
            # Arada uyunup uyanıldı.
            self.last_activity_at = max(self.last_activity_at, now)
            self._backlog = True
            if self.sleep_timer_at is not None:
                log.info("Arada uyunduğu için uyku zamanlayıcısı kapatıldı.")
                self.sleep_timer_at = None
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
        try:
            self._sleep_now()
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
        text = msg.get("text", "")
        command = parse_command(text)
        if command is None:
            self._send(chat_id, "Anlamadım. Butonları kullan ya da /yardim yaz.", KEYBOARD)
            return None

        age = self.clock() - msg.get("date", 0)
        if command in TIME_SENSITIVE and age > self.cfg.max_command_age_s:
            self._send(
                chat_id,
                f"⏭️ /{command} {format_duration(age)} önce gönderilmiş, güvenlik için uygulanmadı. "
                "Hâlâ istiyorsan tekrar gönder.",
            )
            return None
        return self._dispatch(command, chat_id, command_arg(text))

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
            + "😴 /uyku — uyut · /uyku 30 — 30 dk sonra uyut (1,5sa da olur)\n"
            "📊 /durum — açık mı, ne durumda\n"
            "🔒 /kilitle — ekranı kilitle\n"
            "🛌 /hazirda — hazırda beklet (kendi kendine uyanmaz)\n"
            "⏻ /kapat — kapat (onay ister)\n"
            "🔄 /yeniden — yeniden başlat (onay ister)\n"
            "↩️ /iptal — bekleyen kapatmayı ya da uyku zamanlayıcısını durdur\n\n"
            "🎬 <b>Video</b> — 🎬 Video butonu ya da /video: tek mesajlık kumanda\n"
            "▶️ /oynat · ⏸ /durdur · ⏮ /onceki · ⏭ /sonraki\n"
            "⏪ /geri · ⏩ /ileri — 10 sn sar (/ileri 60 = 1 dk)\n"
            "🔊 /ses — ses düzeyi · /ses 40 — %40 yap · /ses + ya da /ses - — 10 aç/kıs\n"
            "🔇 /sessiz — sesi kapat / geri aç\n"
            "📸 /ekran — ekran görüntüsü\n"
            "Uyurken video oynuyorsa önce durdurulur."
            + auto
        )

    def _dispatch(self, command: str, chat_id: int, arg: str = "") -> PowerAction | None:
        if command in VIDEO_COMMANDS:
            self._video_command(command, chat_id, arg)
        elif command in ("start", "menu", "yardim", "help"):
            self._send(chat_id, self.help_text(), KEYBOARD)
        elif command == "durum":
            self._send(chat_id, self._status())
        elif command == "uyku" and arg:
            minutes = video.parse_minutes(arg)
            if minutes is None or minutes > video.MAX_TIMER_MIN:
                self._send(chat_id, "Örnek: /uyku 30 → 30 dk sonra uyur. /uyku 1,5sa da olur (en fazla 12 sa). "
                                    "/uyku 0 zamanlayıcıyı kapatır.")
            else:
                self._send(chat_id, self.set_sleep_timer(minutes))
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
            lines = []
            if self.sleep_timer_at is not None:
                lines.append(self.set_sleep_timer(0))
            if self.power.cancel_shutdown():
                lines.insert(0, "↩️ Kapatma iptal edildi.")
            self._send(chat_id, "\n".join(lines) or "Bekleyen bir kapatma ya da uyku zamanlayıcısı yok.")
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
        if self.media is not None and not self.session_less:
            try:
                line = video.status_line(self.media.now_playing(), self.media.get_volume())
            except Exception as exc:
                log.debug("Durum için medya okunamadı: %s", exc)
            else:
                text += f"\n{line}" if line else ""
        if self.sleep_timer_at is not None:
            text += "\n" + video.timer_line(self.sleep_timer_at, self.clock())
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
        chat_id, message_id = chat["id"], msg.get("message_id")
        data = cq.get("data", "")
        if data.startswith("v:"):
            self._on_video_button(cq["id"], chat_id, message_id, data[2:])
            return None
        self._answer(cq["id"])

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
                self.sleep_timer_at = None
                self._sleep_now()
        elif command == "hazirda":
            text = "🛌 Hazırda bekletmeye geçiyor. Bu modda kendi kendine uyanmaz; açmak için başına gitmek gerekir."

            def run() -> None:
                self.sleep_timer_at = None
                self._sleep_now(hibernate=True)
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

    # --- 🎬 Video ---------------------------------------------------------------------------

    def _video_unavailable(self) -> str | None:
        if self.session_less:
            return "👤 Oturum açık değil (giriş ekranında). Video ve ses kontrolü oturum açılınca çalışır."
        if self.media is None:
            return "Video ve ses kontrolü bu kopyada yok."
        return None

    def _video_command(self, command: str, chat_id: int, arg: str) -> None:
        reason = self._video_unavailable()
        if reason:
            self._send(chat_id, reason)
            return
        try:
            if command == "video":
                self._show_panel(chat_id)
            elif command == "ekran":
                self._send_screenshot(chat_id)
            elif command == "ses":
                volume = self.media.get_volume()
                if arg:
                    level = video.parse_volume(arg, volume.level)
                    if level is None:
                        self._send(chat_id, "Örnek: /ses 40 → %40 yapar. /ses + ya da /ses - → 10 açar/kısar.")
                        return
                    volume = self.media.set_volume(level)
                self._send(chat_id, video.volume_line(volume))
            else:
                action = video.TEXT_ACTIONS[command]
                seconds = video.parse_seconds(arg) if action in ("fwd", "back") else video.SEEK_S
                if seconds is None:
                    self._send(chat_id, f"Örnek: /{command} 30 → 30 sn sarar.")
                    return
                self._send(chat_id, video.run(self.media, action, seconds))
        except Exception as exc:
            log.exception("Video komutu başarısız: %s", command)
            self._send(chat_id, f"⚠️ Yapılamadı: {html.escape(str(exc))}")

    def _on_video_button(self, callback_id: str, chat_id: int, message_id: int | None, action: str) -> None:
        reason = self._video_unavailable()
        if reason:
            self._answer(callback_id, reason)
            return
        if self.patrol_check_active or self._backlog_batch:
            log.info("PC uyurken/kapalıyken basılmış video butonu uygulanmadı: %s", action)
            self._answer(callback_id, "PC uyurken basılmış, uygulanmadı. Tekrar bas.")
            return
        if action == "timer":
            self._answer(callback_id)
            self._show_panel(chat_id, message_id, timer_menu=True)
            return
        if action == "shot":
            self._answer(callback_id, "📸 Ekran görüntüsü alınıyor…")
            self._send_screenshot(chat_id)
            return
        toast: str | None = None
        if action.startswith("t") and action[1:].isdigit():
            toast = self.set_sleep_timer(int(action[1:]))
        elif action != "refresh":
            try:
                toast = video.run(self.media, action)
            except Exception as exc:
                log.exception("Video butonu başarısız: %s", action)
                toast = f"⚠️ Yapılamadı: {exc}"
            if action in ("play", "pause", "next", "prev", "fwd", "back"):
                self.pause(0.5)  # uygulamanın yeni durumu Windows'a bildirmesi için
        self._answer(callback_id, toast)
        self._show_panel(chat_id, message_id)

    def _show_panel(self, chat_id: int, message_id: int | None = None, timer_menu: bool = False) -> None:
        """Video panelini gönderir; message_id verilirse o mesajı günceller."""
        text, muted = video.panel_text(self.media, self.sleep_timer_at, self.clock())
        if timer_menu:
            text += "\n\n" + video.TIMER_PROMPT
            markup = video.timer_markup(self.sleep_timer_at is not None)
        else:
            markup = video.panel_markup(muted)
        if message_id is None:
            self._send(chat_id, text, markup)
        else:
            self._edit(chat_id, message_id, text, markup)

    def _send_screenshot(self, chat_id: int) -> None:
        try:
            self.client.send_chat_action(chat_id, "upload_photo")
        except (NetworkError, TelegramError):
            pass
        try:
            shots = self.media.screenshots()
        except Exception as exc:
            log.warning("Ekran görüntüsü alınamadı: %s", exc)
            self._send(chat_id, f"⚠️ Ekran görüntüsü alınamadı: {html.escape(str(exc))}")
            return
        caption = f"📸 {datetime.fromtimestamp(self.clock()):%H:%M:%S}"
        if len(shots) > 1:
            caption += f" · {len(shots)} ekran"
        if any(shot.mostly_black for shot in shots):
            caption += ("\nSiyah görünen ekranda büyük ihtimalle korumalı bir video (Netflix, HBO gibi) "
                        "oynuyor. Windows bunları ekran görüntüsüne koymaz.")
        try:
            self.client.send_photos(chat_id, [shot.png for shot in shots], caption)
        except (NetworkError, TelegramError) as exc:
            log.warning("Ekran görüntüsü gönderilemedi: %s", exc)
            self._send(chat_id, f"⚠️ Ekran görüntüsü gönderilemedi: {html.escape(str(exc))}")

    # --- Gönderim yardımcıları (hata olursa döngüyü düşürmez) ---------------------------------

    def _send(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        try:
            self.client.send_message(chat_id, text, markup)
        except (NetworkError, TelegramError) as exc:
            log.warning("Mesaj gönderilemedi: %s", exc)

    def _edit(self, chat_id: int, message_id: int | None, text: str, markup: dict | None = None) -> None:
        if message_id is None:
            return
        try:
            self.client.edit_message_text(chat_id, message_id, text, markup)
        except TelegramError as exc:
            if "not modified" in exc.description:
                return  # aynı metin: değişecek bir şey yok
            log.warning("Mesaj düzenlenemedi: %s", exc)
        except NetworkError as exc:
            log.warning("Mesaj düzenlenemedi: %s", exc)

    def _answer(self, callback_query_id: str, text: str | None = None) -> None:
        try:
            self.client.answer_callback_query(callback_query_id, text[:200] if text else None)
        except (NetworkError, TelegramError) as exc:
            log.debug("Buton yanıtlanamadı: %s", exc)

    def notify_owners(self, text: str, markup: dict | None = None) -> bool:
        """Tüm yetkili kullanıcılara mesaj gönderir; en az biri başarılıysa True."""
        ok = False
        for user_id in self.cfg.allowed_user_ids:
            try:
                self.client.send_message(user_id, text, markup)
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
