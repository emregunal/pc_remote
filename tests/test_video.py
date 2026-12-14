"""🎬 Video bölümü: panel, video/ses komutları, ekran görüntüsü, uyku zamanlayıcısı."""

import pytest
from helpers import NOW, FakeClock, callback, make_bot, msg, texts

from pc_remote import video
from pc_remote.bot import KEYBOARD, command_arg, parse_command
from pc_remote.media import FAILED, Shot
from pc_remote.telegram import TelegramError


def video_bot(batches=None, **kw):
    bot, client, power = make_bot(batches, **kw)
    return bot, client, power, bot.media


def panel_buttons(markup):
    return [b["callback_data"] for row in markup["inline_keyboard"] for b in row]


# --- Ayrıştırma ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, cmd, arg", [
    ("🎬 Video", "video", ""),
    ("/ses 40", "ses", "40"),
    ("/uyku 1,5 sa", "uyku", "1,5 sa"),
    ("/oynat", "oynat", ""),
])
def test_parse_video_commands(text, cmd, arg):
    assert parse_command(text) == cmd and command_arg(text) == arg


@pytest.mark.parametrize("arg, minutes", [
    ("30", 30), ("30dk", 30), ("45 dakika", 45), ("1,5sa", 90), ("2 saat", 120), ("0", 0),
    ("yarım", None), ("-5", None),
])
def test_parse_minutes(arg, minutes):
    assert video.parse_minutes(arg) == minutes


@pytest.mark.parametrize("arg, level", [
    ("40", 40), ("%40", 40), ("+", 60), ("-", 40), ("+5", 55), ("-80", 0), ("+80", 100),
    ("150", None), ("çok", None),
])
def test_parse_volume(arg, level):
    assert video.parse_volume(arg, current=50) == level


def test_keyboard_has_video_button():
    assert "🎬 Video" in str(KEYBOARD)


# --- Panel --------------------------------------------------------------------------------

def test_video_button_sends_panel_with_controls():
    bot, client, power, media = video_bot([[msg(1, "🎬 Video")]])
    bot.poll_once()
    _, text, markup = client.sent[-1]
    assert "Dizi &lt;1&gt;" in text  # başlık HTML'e kaçırılır
    assert "Chrome" in text and "1:20 / 1:00:00" in text and "Ses %50" in text
    for action in ("v:play", "v:pause", "v:back", "v:fwd", "v:vup", "v:vdown", "v:mute", "v:shot", "v:timer"):
        assert action in panel_buttons(markup)


def test_panel_without_media_says_nothing_is_playing():
    bot, client, power, media = video_bot([[msg(1, "/video")]])
    media.np = None
    bot.poll_once()
    assert "oynatılan bir video ya da müzik yok" in texts(client)[-1]


def test_panel_still_shows_when_volume_cannot_be_read():
    bot, client, power, media = video_bot([[msg(1, "/video")]])
    media.get_volume = lambda: (_ for _ in ()).throw(RuntimeError("ses kartı yok"))
    bot.poll_once()
    _, text, markup = client.sent[-1]
    assert "Ses düzeyi okunamadı" in text and markup is not None


def test_pause_button_pauses_answers_and_refreshes_panel():
    bot, client, power, media = video_bot([[callback(1, "v:pause")]])
    bot.poll_once()
    assert "pause" in media.calls
    assert client.answers[-1] == ("cb1", "⏸ Durduruldu")
    _, message_id, text, markup = client.edited[-1]
    assert message_id == 500 and "durduruldu" in text and "v:play" in panel_buttons(markup)


def test_play_when_already_playing():
    bot, client, power, media = video_bot([[callback(1, "v:play")]])
    bot.poll_once()
    assert client.answers[-1][1] == "▶️ Zaten oynuyor"


def test_seek_buttons():
    bot, client, power, media = video_bot([[callback(1, "v:fwd")], [callback(2, "v:back")]])
    bot.poll_once()
    bot.poll_once()
    assert ("seek", 10) in media.calls and ("seek", -10) in media.calls
    assert client.answers[0][1] == "⏩ 10 sn ileri sarıldı"


def test_seek_unsupported_is_explained():
    bot, client, power, media = video_bot([[msg(1, "/ileri 60")]])
    media.seek_result = FAILED
    bot.poll_once()
    assert ("seek", 60) in media.calls
    assert "desteklemiyor" in texts(client)[-1]


def test_volume_up_and_down_in_steps_of_ten():
    bot, client, power, media = video_bot([[callback(1, "v:vup")], [callback(2, "v:vdown")], [callback(3, "v:vdown")]])
    for _ in range(3):
        bot.poll_once()
    assert [a for _, a in client.answers] == ["🔊 Ses %60", "🔉 Ses %50", "🔉 Ses %40"]


def test_volume_up_when_muted_only_unmutes():
    bot, client, power, media = video_bot([[callback(1, "v:vup")]])
    media.muted = True
    bot.poll_once()
    assert media.muted is False and media.level == 50
    assert client.answers[-1][1] == "🔈 Ses açıldı: %50"


def test_mute_button_toggles_label():
    bot, client, power, media = video_bot([[callback(1, "v:mute")], [callback(2, "v:unmute")]])
    bot.poll_once()
    assert media.muted is True
    assert "v:unmute" in panel_buttons(client.edited[-1][3])
    bot.poll_once()
    assert media.muted is False
    assert "v:mute" in panel_buttons(client.edited[-1][3])


def test_volume_never_goes_above_100():
    bot, client, power, media = video_bot([[callback(1, "v:vup")]])
    media.level = 95
    bot.poll_once()
    assert media.level == 100 and "en yüksek" in client.answers[-1][1]


def test_media_error_shows_on_button():
    bot, client, power, media = video_bot([[callback(1, "v:play")]])
    media.fail = RuntimeError("medya servisi cevap vermedi")
    bot.poll_once()
    assert "medya servisi cevap vermedi" in client.answers[-1][1]


def test_unchanged_panel_edit_is_not_an_error(caplog):
    bot, client, power, media = video_bot([[callback(1, "v:refresh")]])
    client.fail_edit_with = TelegramError(400, "Bad Request: message is not modified")
    bot.poll_once()
    assert "düzenlenemedi" not in caplog.text


# --- Yazılı komutlar ----------------------------------------------------------------------

def test_text_commands_play_and_pause():
    bot, client, power, media = video_bot([[msg(1, "/durdur")], [msg(2, "/oynat")]])
    bot.poll_once()
    bot.poll_once()
    assert texts(client) == ["⏸ Durduruldu", "▶️ Oynatılıyor"]


def test_set_volume_with_command():
    bot, client, power, media = video_bot([[msg(1, "/ses 30")], [msg(2, "/ses")], [msg(3, "/ses yüksek")]])
    for _ in range(3):
        bot.poll_once()
    assert media.level == 30
    assert texts(client)[0].startswith("🔊 Ses %30") and texts(client)[1].startswith("🔊 Ses %30")
    assert "Örnek" in texts(client)[2]


def test_silent_command_toggles_mute():
    bot, client, power, media = video_bot([[msg(1, "/sessiz")], [msg(2, "/sessiz")]])
    bot.poll_once()
    assert media.muted is True and texts(client)[-1] == "🔇 Ses kapatıldı"
    bot.poll_once()
    assert media.muted is False


def test_old_play_command_is_skipped():
    bot, client, power, media = video_bot([[msg(1, "/oynat", age=3600)]])
    bot.poll_once()
    assert "play" not in media.calls
    assert "uygulanmadı" in texts(client)[-1]


def test_video_commands_need_a_session():
    bot, client, power, media = video_bot([[msg(1, "/oynat")], [callback(2, "v:pause")]])
    bot.session_less = True
    bot.poll_once()
    bot.poll_once()
    assert media.calls == []
    assert "Oturum açık değil" in texts(client)[-1]
    assert "Oturum açık değil" in client.answers[-1][1]


# --- PC uyurken basılmış butonlar -----------------------------------------------------------

def test_buttons_pressed_while_pc_slept_are_ignored_during_patrol():
    bot, client, power, media = video_bot([[callback(1, "v:play")]])
    bot.patrol_check_active = True
    bot.poll_once()
    assert "play" not in media.calls and "uygulanmadı" in client.answers[-1][1]


def test_backlog_after_wake_is_ignored_but_later_presses_work():
    clock = FakeClock(NOW)
    bot, client, power, media = video_bot([[callback(1, "v:pause")], [callback(2, "v:pause")]], clock=clock)
    bot._backlog = True  # uyanış ya da açılış sonrası ilk sorgu, hemen döndü
    bot.poll_once()
    assert "pause" not in media.calls
    bot.poll_once()  # sonraki sorgu: yeni basış
    assert "pause" in media.calls


def test_first_poll_that_waited_for_a_press_is_not_backlog():
    clock = FakeClock(NOW)
    bot, client, power, media = video_bot(clock=clock)
    bot._backlog = True

    def slow_updates(offset, timeout_s=30, limit=100):
        clock.advance(20)  # uzun sorgu 20 sn bekledi, sonra basış geldi
        return [callback(1, "v:pause")]

    client.get_updates = slow_updates
    bot.poll_once()
    assert "pause" in media.calls


def test_wake_from_sleep_marks_next_poll_as_backlog():
    clock = FakeClock(NOW)
    bot, client, power, media = video_bot(clock=clock)
    bot.check_idle_sleep()
    clock.advance(3600)  # arada uyundu
    bot.check_idle_sleep()
    assert bot._backlog is True


# --- Ekran görüntüsü --------------------------------------------------------------------------

def test_screenshot_is_sent_as_photos():
    bot, client, power, media = video_bot([[msg(1, "/ekran")]])
    media.shots = [Shot(b"A", 1, 1, False), Shot(b"B", 1, 1, True)]
    bot.poll_once()
    chat_id, images, caption = client.photos[-1]
    assert images == [b"A", b"B"] and "2 ekran" in caption and "korumalı" in caption


def test_screenshot_button_answers_first():
    bot, client, power, media = video_bot([[callback(1, "v:shot")]])
    bot.poll_once()
    assert "alınıyor" in client.answers[-1][1] and client.photos


def test_screenshot_failure_is_reported():
    bot, client, power, media = video_bot([[msg(1, "/ekran")]])
    media.fail = RuntimeError("Ekran kilitli")
    bot.poll_once()
    assert client.photos == [] and "Ekran kilitli" in texts(client)[-1]


# --- Uyku zamanlayıcısı -----------------------------------------------------------------------

def timer_bot(batches=None, idle=3600.0):
    clock = FakeClock(NOW)
    bot, client, power, media = video_bot(batches, clock=clock, idle=idle, idle_sleep_min=0)
    hooks = []
    bot.before_sleep = lambda: hooks.append("arm")
    return bot, client, power, media, clock, hooks


def run_loop(bot, clock, minutes, step=30):
    for _ in range(int(minutes * 60 / step)):
        clock.advance(step)
        bot.check_idle_sleep()
        bot.check_sleep_timer()


def test_sleep_timer_pauses_video_then_sleeps():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku 30")]])
    bot.poll_once()
    assert "30 dk sonra uyuyacak" in texts(client)[-1]
    assert power.calls == []  # hemen uyumaz
    run_loop(bot, clock, 29.5)
    assert power.calls == []
    run_loop(bot, clock, 0.5)
    assert power.calls == ["sleep"] and hooks == ["arm"]
    assert media.calls.index("pause_all") < len(media.calls)  # uyumadan önce video durdu
    assert "zamanlayıcısı doldu" in texts(client)[-1]
    assert bot.sleep_timer_at is None


def test_sleep_timer_from_panel_button():
    bot, client, power, media, clock, hooks = timer_bot([[callback(1, "v:timer")], [callback(2, "v:t45")]])
    bot.poll_once()
    assert "v:t45" in panel_buttons(client.edited[-1][3])
    bot.poll_once()
    assert bot.sleep_timer_at == NOW + 45 * 60
    assert "45 dk sonra uyuyacak" in client.answers[-1][1]
    assert "45 dk sonra uyuyacak" in client.edited[-1][2]


def test_sleep_timer_cancelled_with_iptal():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku 30")], [msg(2, "/iptal")]])
    bot.poll_once()
    bot.poll_once()
    assert bot.sleep_timer_at is None and "zamanlayıcısı kapatıldı" in texts(client)[-1]
    run_loop(bot, clock, 40)
    assert power.calls == ["cancel"]


def test_sleep_timer_waits_if_someone_is_at_the_pc():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku 15")]], idle=10)
    bot.poll_once()
    run_loop(bot, clock, 16)
    assert power.calls == [] and "kullanılıyor" in texts(client)[-1]


def test_sleep_timer_is_dropped_when_pc_slept_meanwhile():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku 60")]])
    bot.poll_once()
    bot.check_idle_sleep()
    clock.advance(3 * 3600)  # başka yoldan uyudu, 3 saat sonra uyandı
    bot.check_idle_sleep()
    bot.check_sleep_timer()
    assert power.calls == [] and bot.sleep_timer_at is None


def test_bad_timer_argument_shows_example():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku yarın")]])
    bot.poll_once()
    assert bot.sleep_timer_at is None and "Örnek" in texts(client)[-1]


def test_status_shows_media_and_timer():
    bot, client, power, media, clock, hooks = timer_bot([[msg(1, "/uyku 30")], [msg(2, "/durum")]])
    bot.poll_once()
    bot.poll_once()
    status = texts(client)[-1]
    assert "Dizi &lt;1&gt; (Chrome)" in status and "Ses %50" in status and "30 dk sonra uyuyacak" in status


def test_sleep_command_pauses_video_first():
    bot, client, power, media = video_bot([[msg(1, "/uyku")]])
    bot.poll_once()
    assert "pause_all" in media.calls and power.calls == ["sleep"]


def test_help_lists_video_commands():
    bot, client, power, media = video_bot([[msg(1, "/yardim")]])
    bot.poll_once()
    for word in ("/video", "/oynat", "/durdur", "/ses 40", "/ekran", "/uyku 30"):
        assert word in texts(client)[-1]
