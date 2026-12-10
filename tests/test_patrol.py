import threading

from helpers import NOW, FakeClock, FakeTimer, make_bot, msg, texts

from pc_remote.patrol import CHECK_TIMEOUT_S, INTERRUPTED, NORMAL, SLEPT, STAY, USER, Patrol

HOUR = 3600


def setup(due_offset=-5.0, idle=10_000.0, patrol_min=60):
    """Zamanlayıcının `due_offset` sn önce çaldığı bir uyanış anı kurar."""
    clock = FakeClock(NOW)
    bot, client, power = make_bot(clock=clock, patrol_min=patrol_min)
    timer = FakeTimer(due_at=NOW + due_offset)
    idle_box = {"idle": idle}
    hooks = {"on_wait": lambda: None}

    def wait(seconds):
        clock.advance(seconds)
        hooks["on_wait"]()

    patrol = Patrol(bot, power, timer, interval_s=patrol_min * 60,
                    idle_fn=lambda: idle_box["idle"], clock=clock, wait=wait)
    return patrol, bot, client, power, timer, clock, idle_box, hooks


def test_wake_long_before_timer_is_normal():
    patrol, bot, client, power, timer, *_ = setup(due_offset=+1800)
    assert patrol.handle_resume() == NORMAL
    assert power.calls == [] and power.awake == []


def test_one_minute_interval_for_testing():
    # 1 dk aralık: zamanlayıcıdan 40 sn önceki uyanış nöbet sayılmamalı (tolerans 30 sn).
    patrol, bot, client, power, timer, *_ = setup(due_offset=+40, patrol_min=1)
    assert patrol.handle_resume() == NORMAL
    patrol, bot, client, power, timer, clock, idle, hooks = setup(due_offset=-2, patrol_min=1)
    hooks["on_wait"] = lambda: setattr(bot, "last_poll_started_at", clock())
    assert patrol.handle_resume() == SLEPT
    assert timer.due_at == clock() + 60


def test_disabled_patrol_is_always_normal():
    patrol, bot, client, power, timer, *_ = setup(patrol_min=0)
    assert patrol.handle_resume() == NORMAL
    assert power.calls == []


def test_no_request_goes_back_to_sleep_and_rearms():
    patrol, bot, client, power, timer, clock, idle, hooks = setup()

    def main_loop_polls():  # ana döngü uyanıştan sonra bir sorguyu bitirmiş olsun
        bot.last_poll_started_at = clock()

    hooks["on_wait"] = main_loop_polls
    assert patrol.handle_resume() == SLEPT
    assert power.calls == ["sleep"]
    assert timer.due_at == clock() + HOUR
    assert power.awake[0] is True and power.awake[-1] is False  # kontrol boyunca uyanık tutuldu
    assert bot.patrol_check_active is False


def test_wake_request_during_check_keeps_pc_on():
    patrol, bot, client, power, timer, clock, idle, hooks = setup()
    client.batches = [[msg(1, "☀️ Uyandır", age=1800)]]

    def main_loop_polls():
        bot.poll_once()  # ana döngü bekleyen /uyandir'ı işler

    hooks["on_wait"] = main_loop_polls
    assert patrol.handle_resume() == STAY
    assert power.calls == []
    assert bot.stay_awake is True
    assert "Uyandım" in texts(client)[-1]


def test_user_at_keyboard_is_not_put_back_to_sleep():
    patrol, bot, client, power, timer, clock, idle, hooks = setup()

    def user_moves_mouse():
        idle["idle"] = 0.5

    hooks["on_wait"] = user_moves_mouse
    assert patrol.handle_resume() == USER
    assert power.calls == []


def test_no_network_still_sleeps_after_timeout():
    patrol, bot, client, power, timer, clock, *_ = setup()
    assert patrol.handle_resume() == SLEPT
    assert clock() - NOW >= CHECK_TIMEOUT_S
    assert power.calls == ["sleep"]


def test_sleep_in_the_middle_of_check_interrupts_it():
    patrol, bot, client, power, timer, clock, idle, hooks = setup()
    hooks["on_wait"] = lambda: clock.advance(HOUR)  # ana döngü /uyku ile uyuttu, saat sıçradı
    assert patrol.handle_resume() == INTERRUPTED
    assert power.calls == []


def test_other_program_sleeping_pc_during_check_does_not_stop_patrol():
    # 08.12 11:02: kontrol sürerken başka bir program PC'yi uyuttu. Çalmış zamanlayıcının yerine
    # yenisi kurulmadığı için PC 7 saat hiç uyanmadı, iki ☀️ Uyandır cevapsız kaldı.
    patrol, bot, client, power, timer, clock, idle, hooks = setup()
    hooks["on_wait"] = lambda: clock.advance(HOUR)  # kontrolün ortasında dışarıdan uyutuldu
    assert patrol.handle_resume() == INTERRUPTED
    assert timer.due_at == NOW + HOUR  # yeni zamanlayıcı uyanır uyanmaz kurulmuştu

    hooks["on_wait"] = lambda: setattr(bot, "last_poll_started_at", clock())
    assert patrol.handle_resume() == SLEPT  # o zamanlayıcıyla uyandı, nöbet sürüyor
    assert timer.due_at == clock() + HOUR


def test_user_wake_also_rearms_right_away():
    patrol, bot, client, power, timer, clock, *_ = setup(due_offset=+1800)
    assert patrol.handle_resume() == NORMAL
    assert timer.due_at == NOW + HOUR


def test_sleep_command_arms_timer_one_interval_ahead():
    patrol, bot, client, power, timer, clock, *_ = setup(due_offset=+99_999)
    bot.before_sleep = patrol.arm
    client.batches = [[msg(1, "/uyku")]]
    bot.poll_once()
    assert power.calls == ["sleep"]
    assert timer.due_at == NOW + HOUR


class ScriptedStop(threading.Event):
    """rearm_loop için: her wait çağrısında saati ilerletir, `ticks` tur sonra durur."""

    def __init__(self, clock, steps):
        super().__init__()
        self.clock = clock
        self.steps = list(steps)

    def wait(self, timeout=None):
        if not self.steps:
            return True
        self.clock.advance(self.steps.pop(0))
        return False


def test_rearm_loop_does_not_move_timer_right_after_resume():
    patrol, bot, client, power, timer, clock, *_ = setup()
    due_before = timer.due_at
    # 1. tur: 60 sn (normal) -> kaydırır. 2. tur: 1 saat sıçrama (uykudan dönüş) -> dokunmaz.
    patrol.rearm_loop(ScriptedStop(clock, [60]), every_s=60)
    assert timer.due_at == clock() + HOUR
    armed = timer.due_at
    patrol.rearm_loop(ScriptedStop(clock, [HOUR + 60]), every_s=60)
    assert timer.due_at == armed  # handle_resume zamanlayıcının çaldığını hâlâ görebilmeli
    assert due_before != armed


def test_hibernate_disarms_and_rearm_loop_skips_until_resume():
    patrol, bot, client, power, timer, clock, *_ = setup()
    patrol.disarm()
    assert timer.due_at is None and timer.cancelled == 1

    patrol.rearm_loop(ScriptedStop(clock, [60, 60]), every_s=60)
    assert timer.due_at is None  # hazırda beklerken yeniden kurulmadı

    assert patrol.handle_resume() == NORMAL  # zamanlayıcı yoktu: normal uyanış
    patrol.rearm_loop(ScriptedStop(clock, [60]), every_s=60)
    assert timer.due_at == clock() + HOUR  # uyandıktan sonra nöbet devam ediyor


# --- Sessiz saatler (21:00–09:00) --------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

TR = timezone(timedelta(hours=3))


def at(hhmm, day=14):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=TR).timestamp()


def quiet_patrol(now, patrol_min=60, quiet=(21, 9)):
    clock = FakeClock(now)
    bot, client, power = make_bot(clock=clock, patrol_min=patrol_min)
    timer = FakeTimer()
    patrol = Patrol(bot, power, timer, interval_s=patrol_min * 60, idle_fn=lambda: 10_000.0,
                    clock=clock, wait=clock.advance, quiet_hours=quiet, tz=TR)
    return patrol, timer


def test_daytime_check_is_one_interval_ahead():
    patrol, timer = quiet_patrol(at("14:00"))
    patrol.arm()
    assert timer.due_at == at("15:00")


def test_last_check_before_quiet_hours_is_pulled_to_2059():
    # 20:10 + 60 dk = 21:10 sessiz saatte; 20:59'da son bir kez bakmalı.
    patrol, timer = quiet_patrol(at("20:10"))
    patrol.arm()
    assert timer.due_at == at("20:59")


def test_no_checks_during_quiet_hours():
    for now in ("20:57", "21:00", "23:30"):
        patrol, timer = quiet_patrol(at(now))
        patrol.arm()
        assert timer.due_at == at("09:00", day=15), now
    for now in ("00:30", "07:30"):
        patrol, timer = quiet_patrol(at(now, day=15))
        patrol.arm()
        assert timer.due_at == at("09:00", day=15), now


def test_quiet_hours_off_keeps_plain_interval():
    patrol, timer = quiet_patrol(at("23:30"), quiet=None)
    patrol.arm()
    assert timer.due_at == at("00:30", day=15)


def test_patrol_check_at_0900_goes_back_to_sleep_and_rearms_for_1000():
    patrol, timer = quiet_patrol(at("23:00"))
    patrol.arm()
    patrol.clock.t = timer.due_at + 3  # 09:00'da zamanlayıcıyla uyandı
    patrol.bot.last_poll_started_at = patrol.clock()
    assert patrol.handle_resume() == SLEPT
    assert timer.due_at == at("10:00", day=15) + 3


def test_sleeping_at_0830_checks_at_0930():
    patrol, timer = quiet_patrol(at("08:30", day=15))
    patrol.arm()
    assert timer.due_at == at("09:30", day=15)


# --- Gece kendiliğinden açılış (Windows Update yeniden başlatması) ------------------------

def boot_patrol(now, idle=10_000.0):
    patrol, timer = quiet_patrol(now)
    idle_box = {"idle": idle}
    patrol.idle_fn = lambda: idle_box["idle"]

    def wait(seconds):
        patrol.clock.advance(seconds)
        idle_box["idle"] += seconds

    patrol.wait = wait
    return patrol, timer, idle_box


def test_unattended_night_boot_goes_back_to_sleep_after_grace():
    patrol, timer, _ = boot_patrol(at("06:07", day=15))
    assert patrol.sleep_if_unattended_boot(grace_s=900) is True
    assert patrol.power.calls == ["sleep"]
    assert patrol.clock() - at("06:07", day=15) >= 900
    assert timer.due_at == at("09:00", day=15)
    assert "tekrar uyuyorum" in texts(patrol.bot.client)[-1]


def test_night_boot_with_user_login_stays_on():
    patrol, timer, _ = boot_patrol(at("23:30"), idle=20.0)  # kullanıcı şifresini az önce yazdı
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []


def test_night_boot_user_touches_mouse_later_stays_on():
    patrol, timer, idle = boot_patrol(at("02:00", day=15))
    patrol.wait = lambda s: (patrol.clock.advance(s), idle.__setitem__("idle", 1.0))
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []


def test_daytime_boot_is_left_alone():
    patrol, timer, _ = boot_patrol(at("14:00"))
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []


def test_night_boot_wake_request_keeps_pc_on():
    patrol, timer, _ = boot_patrol(at("06:07", day=15))
    patrol.bot.stay_awake = True
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []


def test_session_less_night_boot_sleeps_when_nobody_logs_in():
    patrol, timer, _ = boot_patrol(at("06:33", day=15))
    patrol.idle_fn = lambda: None  # oturum yok: klavye/fare okunamıyor
    assert patrol.sleep_if_unattended_boot(grace_s=900) is True
    assert patrol.power.calls == ["sleep"]
    assert timer.due_at == at("09:00", day=15)


def test_session_less_night_boot_stays_on_when_user_logs_in():
    start = at("06:33", day=15)
    patrol, timer, _ = boot_patrol(start)
    session = {"open": False}
    patrol.idle_fn = lambda: 0.0 if session["open"] else None

    def wait(seconds):
        patrol.clock.advance(seconds)
        session["open"] = patrol.clock() - start > 300  # 5 dk sonra oturum açıldı

    patrol.wait = wait
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []


def test_night_boot_reaching_0900_is_left_on():
    patrol, timer, _ = boot_patrol(at("08:50", day=15))
    assert patrol.sleep_if_unattended_boot(grace_s=900) is False
    assert patrol.power.calls == []
