"""Otomatik uyku: 60 dk kimse kullanmazsa PC kendiliğinden uyur, 5 dk önce haber verir."""

from helpers import NOW, FakeClock, make_bot, msg, texts

from pc_remote.power import ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED

MIN = 60


def setup(idle_sleep_min=60):
    clock = FakeClock(NOW)
    idle = {"since": NOW - 10 * 3600}  # son klavye/fare hareketi: 10 saat önce
    bot, client, power = make_bot(clock=clock, idle=lambda: clock() - idle["since"],
                                  idle_sleep_min=idle_sleep_min)
    hooks = []
    bot.before_sleep = lambda: hooks.append("before_sleep")
    return bot, client, power, clock, idle, hooks


def run(bot, clock, minutes, step=30):
    """Ana döngü gibi: her `step` sn'de bir kontrol."""
    for _ in range(int(minutes * MIN / step)):
        clock.advance(step)
        bot.check_idle_sleep()


def test_warns_five_minutes_before_then_sleeps():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 54)
    assert client.sent == [] and power.calls == []
    run(bot, clock, 1)
    assert len(client.sent) == 1 and "5 dk sonra" in texts(client)[0] and "Uyandır" in texts(client)[0]
    run(bot, clock, 4.5)
    assert power.calls == [] and len(client.sent) == 1  # uyarı bir kez
    run(bot, clock, 0.5)
    assert power.calls == ["sleep"]
    assert hooks == ["before_sleep"]  # nöbet zamanlayıcısı kuruldu
    assert "kimse kullanmadığı için" in texts(client)[-1]


def test_keyboard_use_restarts_the_count():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 50)
    idle["since"] = clock()  # biri fareye dokundu
    run(bot, clock, 59)
    assert power.calls == []
    run(bot, clock, 1)
    assert power.calls == ["sleep"]


def test_movie_or_download_keeps_pc_awake():
    bot, client, power, clock, idle, hooks = setup()
    for flag in (ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED):
        power.requests = flag
        run(bot, clock, 120)
        assert power.calls == [] and client.sent == []
    power.requests = 0
    run(bot, clock, 60)
    assert power.calls == ["sleep"]


def test_wake_button_after_warning_gives_another_hour():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 55)
    assert "5 dk sonra" in texts(client)[-1]
    client.batches = [[msg(1, "☀️ Uyandır", now=clock())]]
    bot.poll_once()
    assert bot.stay_awake is True and "60 dk kimse kullanmazsa" in texts(client)[-1]
    run(bot, clock, 59)
    assert power.calls == []
    # Açık tutma isteği bizim: okurken bırakılmalı ki kendimizi "kullanılıyor" saymayalım.
    assert power.request_reads[-1] is True
    run(bot, clock, 1)
    assert power.calls == ["sleep"]
    assert bot.stay_awake is False and power.awake[-1] is False


def test_waking_from_sleep_restarts_the_count():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 50)
    clock.advance(3 * 3600)  # arada uyudu, nöbet ya da kullanıcı uyandırdı
    bot.check_idle_sleep()
    assert client.sent == []
    run(bot, clock, 59)
    assert power.calls == []
    run(bot, clock, 1)
    assert power.calls == ["sleep"]


def test_count_restarts_after_auto_sleep():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 60)
    assert power.calls == ["sleep"]
    run(bot, clock, 50)
    assert power.calls == ["sleep"]


def test_failed_sleep_is_not_retried_every_loop():
    bot, client, power, clock, idle, hooks = setup()

    def broken_sleep():
        power.calls.append("sleep")
        raise OSError("SetSuspendState başarısız")

    power.sleep = broken_sleep
    run(bot, clock, 60)
    run(bot, clock, 30)
    assert power.calls == ["sleep"]
    assert "Uykuya geçemedim" in texts(client)[-1]


def test_patrol_check_is_left_to_patrol():
    bot, client, power, clock, idle, hooks = setup()
    bot.patrol_check_active = True
    run(bot, clock, 120)
    assert power.calls == [] and client.sent == []


def test_zero_disables_auto_sleep():
    bot, client, power, clock, idle, hooks = setup(idle_sleep_min=0)
    run(bot, clock, 300)
    assert power.calls == [] and client.sent == []


def test_status_shows_time_left():
    bot, client, power, clock, idle, hooks = setup()
    run(bot, clock, 20)
    client.batches = [[msg(1, "/durum", now=clock())]]
    bot.poll_once()
    assert "40 dk sonra uyuyacak" in texts(client)[-1]
    assert power.calls == []  # /durum sayacı sıfırlamaz ama uyutmaz da


def test_help_mentions_auto_sleep():
    bot, client, power, clock, idle, hooks = setup()
    client.batches = [[msg(1, "/yardim", now=clock())]]
    bot.poll_once()
    assert "60 dk kimse kullanmazsa" in texts(client)[-1]
