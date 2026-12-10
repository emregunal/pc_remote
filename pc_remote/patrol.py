"""Nöbet modu: ek cihaz olmadan uzaktan uyandırma.

PC uyurken bir uyandırma zamanlayıcısı onu belirli aralıklarla (varsayılan 60 dk) kısa
süreliğine uyandırır. Uyanınca bot Telegram'da bekleyen mesajları işler:
  - /uyandir geldiyse  -> açık kalır (sen /uyku diyene kadar)
  - başında biri varsa -> açık kalır, normal uyanış sayılır
  - hiçbir şey yoksa   -> zamanlayıcıyı yeniden kurup tekrar uyur

Zamanlayıcı PC açıkken de dakikada bir ileri kaydırılır. Böylece PC hangi yolla uyursa
uyusun (/uyku, güç düğmesi, Başlat menüsü) en geç bir aralık sonra kontrol yapılır.

Sessiz saatlerde (varsayılan 21:00–09:00) kontrol için uyanılmaz: o aralığa düşen kontrol
sessiz saatlerin bitişine (09:00) kaydırılır.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, tzinfo
from typing import Callable, Protocol

from .bot import Bot, Power

log = logging.getLogger(__name__)

# Zamanlayıcının çalma anından bu kadar önce olan uyanışlar başka bir sebepten (kullanıcı,
# WoL...) sayılır.
EARLY_TOLERANCE_S = 120
# Uyandıktan sonra bekleyen mesajların işlenmesi için en fazla bu kadar beklenir (ağ gelmezse).
CHECK_TIMEOUT_S = 180
# Kontrol sırasında saat bundan fazla sıçradıysa arada yine uyunmuş demektir.
JUMP_S = 30

SLEPT, STAY, USER, NORMAL, INTERRUPTED = "slept", "stay", "user", "normal", "interrupted"
# Sessiz saatlerden önceki son kontrol, şu andan en az bu kadar sonra olmalı.
MIN_GAP_S = 300
# Sessiz saatlerde açılan PC, bu kadar süre kimse dokunmazsa tekrar uyur.
BOOT_GRACE_S = 15 * 60
BOOT_POLL_S = 30.0
USER_LOGIN_MARGIN_S = 120


def _next_at_hour(after: datetime, hour: int) -> datetime:
    """`after`dan sonraki ilk saat:00 anı."""
    at = after.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at > after else at + timedelta(days=1)


class Timer(Protocol):
    due_at: float | None

    def arm_at(self, unix_time: float) -> None: ...
    def cancel(self) -> None: ...


class Patrol:
    def __init__(
        self,
        bot: Bot,
        power: Power,
        timer: Timer,
        *,
        interval_s: int,
        idle_fn: Callable[[], float | None],
        clock: Callable[[], float] = time.time,
        wait: Callable[[float], None] = time.sleep,
        quiet_hours: tuple[int, int] | None = None,
        tz: tzinfo | None = None,  # None = bilgisayarın yerel saati
    ):
        self.bot = bot
        self.power = power
        self.timer = timer
        self.interval_s = interval_s
        self.idle_fn = idle_fn
        self.clock = clock
        self.wait = wait
        self.quiet_hours = quiet_hours
        self.tz = tz
        self._disarmed = False

    @property
    def enabled(self) -> bool:
        return self.interval_s > 0

    # --- Zamanlayıcı ------------------------------------------------------------------

    def arm(self) -> None:
        if self.enabled:
            self._disarmed = False
            self.timer.arm_at(self.next_check_at(self.clock()))

    def next_check_at(self, now: float) -> float:
        """Bir aralık sonrası. O an sessiz saatlere düşüyorsa sessiz saatler başlamadan hemen
        önce (yeterince vakit varsa) ya da sessiz saatlerin bittiği an."""
        due = now + self.interval_s
        if not self.in_quiet_hours(due):
            return due
        start, end = self.quiet_hours
        wake = _next_at_hour(datetime.fromtimestamp(due, self.tz), end)
        # 20:10'da uyuyan PC 21:10 yerine 20:59'da baksın; yoksa 20:15'te gelen istek 09:00'u bekler.
        last = _next_at_hour(datetime.fromtimestamp(now, self.tz), start).timestamp() - 60
        if now + MIN_GAP_S <= last < wake.timestamp():
            return last
        return wake.timestamp()

    def in_quiet_hours(self, t: float) -> bool:
        if not self.quiet_hours:
            return False
        start, end = self.quiet_hours
        hour = datetime.fromtimestamp(t, self.tz).hour
        return start <= hour < end if start < end else (hour >= start or hour < end)

    def disarm(self) -> None:
        """Hazırda bekletme öncesi: her saat hiberfil yazmak diski yorar, o modda nöbet yok."""
        self._disarmed = True
        self.timer.cancel()

    def rearm_loop(self, stop: threading.Event, every_s: float = 60.0) -> None:
        prev = self.clock()
        while not stop.wait(every_s):
            now = self.clock()
            jumped, prev = now - prev > every_s + JUMP_S, now
            if jumped:
                # Az önce uykudan dönüldü. Zamanlayıcıyı şimdi kaydırırsak handle_resume
                # "zamanlayıcıyla uyanmadım" sanır ve PC'yi tekrar uyutmaz. Ona bırak.
                continue
            if not self._disarmed:
                self._arm_safely()

    # --- Gece kendiliğinden açılış ----------------------------------------------------------

    def sleep_if_unattended_boot(self, grace_s: float = BOOT_GRACE_S) -> bool:
        """Bilgisayar sessiz saatlerde açıldıysa (ör. Windows Update gece yeniden başlattı) ve
        `grace_s` boyunca kimse klavyeye/fareye dokunmadıysa tekrar uyutur. Uyuttuysa True."""
        started = prev = self.clock()
        if not self.enabled or not self.in_quiet_hours(started):
            return False
        log.info("Sessiz saatlerde açıldı; %d dk kimse kullanmazsa tekrar uyunacak.", grace_s // 60)
        while True:
            now = self.clock()
            if now - prev > BOOT_POLL_S + JUMP_S:
                return False  # arada uyunup uyanıldı; o uyanışı handle_resume ele alır
            prev = now
            if self.bot.stay_awake:
                return False
            idle = self.idle_fn()
            # Oturumu elle açan kullanıcı, bot başlamadan hemen önce klavyeye dokunmuş olur.
            if idle is not None and idle < now - started + USER_LOGIN_MARGIN_S:
                log.info("Gece açılışı: başında biri var, açık kalınıyor.")
                return False
            if not self.in_quiet_hours(now):
                return False
            if now - started >= grace_s:
                break
            self.wait(BOOT_POLL_S)

        with self.bot.lock:  # /uyandir ile yarışmasın
            if self.bot.stay_awake:
                return False
            self.arm()
            due = datetime.fromtimestamp(self.timer.due_at or 0, self.tz).strftime("%H:%M")
            log.info("Gece açılışı: kimse kullanmadı, tekrar uyunuyor. Sonraki kontrol %s.", due)
            self.bot.notify_owners(
                "🌙 Gece kendiliğinden açıldım (muhtemelen Windows güncellemesi). Kimse kullanmadığı "
                f"için tekrar uyuyorum, {due}'da mesajlarına bakarım."
            )
            self.power.sleep()
        return True

    # --- Uyanış ------------------------------------------------------------------------

    def handle_resume(self) -> str:
        """Uykudan dönüşte çağrılır. Sonuç: slept / stay / user / normal / interrupted."""
        resumed_at = self.clock()
        due = self.timer.due_at
        self._disarmed = False
        # Kısa aralıklarda (ör. test için 1 dk) tolerans aralığın yarısını geçmesin.
        tolerance = min(EARLY_TOLERANCE_S, self.interval_s / 2)
        by_timer = self.enabled and due is not None and resumed_at >= due - tolerance
        # Çalan zamanlayıcı bir daha çalmaz: bir sonrakini hemen kur. Kontrol bitmeden PC başka
        # bir yoldan uyutulursa (ör. başka bir programın uyku komutu) nöbet yine de sürsün.
        self._arm_safely()
        if not by_timer:
            return NORMAL
        log.info("Nöbet kontrolü: zamanlayıcıyla uyanıldı.")
        return self._check(resumed_at)

    def _arm_safely(self) -> None:
        if not self.enabled:
            return
        try:
            self.arm()
        except Exception:
            log.exception("Uyandırma zamanlayıcısı kurulamadı")

    def _check(self, resumed_at: float) -> str:
        bot = self.bot
        # Kontrol bitene kadar Windows'un "gözetimsiz uyanma" sonrası kendiliğinden uyumasını engelle.
        self.power.keep_awake(True)
        bot.patrol_check_active = True
        try:
            deadline = resumed_at + CHECK_TIMEOUT_S
            prev = resumed_at
            while True:
                now = self.clock()
                if now - prev > JUMP_S:
                    log.info("Kontrol sırasında yeniden uyunmuş; yeni uyanış ayrıca ele alınacak.")
                    return INTERRUPTED
                prev = now
                if bot.stay_awake:
                    log.info("Nöbet: uyandırma isteği geldi, açık kalınıyor.")
                    return STAY
                idle = self.idle_fn()
                if idle is not None and idle < now - resumed_at:
                    log.info("Nöbet: başında biri var, tekrar uyutulmuyor.")
                    return USER
                if bot.last_poll_started_at >= resumed_at:
                    break  # uyandıktan sonra başlayan bir Telegram sorgusu bitti: bekleyen mesaj yok
                if now >= deadline:
                    log.warning("Nöbet: %d sn içinde Telegram'a ulaşılamadı.", CHECK_TIMEOUT_S)
                    break
                self.wait(1.0)

            with bot.lock:  # /uyandir ile yarışmasın
                if bot.stay_awake:
                    return STAY
                bot.patrol_check_active = False
                self.arm()
                self.power.keep_awake(False)
                log.info("Nöbet: istek yok, %s tekrar bakılacak. Uyunuyor.",
                         datetime.fromtimestamp(self.timer.due_at or 0, self.tz).strftime("%d.%m %H:%M"))
                self.power.sleep()
            return SLEPT
        finally:
            bot.patrol_check_active = False
            self.power.keep_awake(False)
