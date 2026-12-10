import threading

import pytest
from helpers import NOW, STRANGER, callback, make_bot, msg, texts

from pc_remote.bot import KEYBOARD, ResumeWatcher, parse_command
from pc_remote.telegram import NetworkError

# --- Komut ayrıştırma ---------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("/uyku", "uyku"),
        ("/UYKU", "uyku"),
        ("/uyku@BenimBot", "uyku"),
        ("/start 123456", "start"),
        ("😴 Uyku", "uyku"),
        ("☀️ Uyandır", "uyandir"),
        ("⏻ Kapat", "kapat"),
        ("merhaba", None),
        ("/", None),
        ("", None),
    ],
)
def test_parse_command(text, expected):
    assert parse_command(text) == expected


# --- Yetki --------------------------------------------------------------------------------

def test_stranger_is_ignored_silently():
    bot, client, power = make_bot([[msg(1, "/uyku", user=STRANGER)]])
    bot.poll_once()
    assert power.calls == []
    assert client.sent == []


def test_owner_in_group_chat_is_ignored():
    bot, client, power = make_bot([[msg(1, "/uyku", chat_type="group")]])
    bot.poll_once()
    assert power.calls == []


def test_stranger_cannot_press_confirm_button():
    bot, client, power = make_bot([[callback(1, "ok:kapat", user=STRANGER)]])
    bot.poll_once()
    assert power.calls == []


def test_stranger_cannot_keep_pc_awake():
    bot, client, power = make_bot([[msg(1, "/uyandir", user=STRANGER)]])
    bot.poll_once()
    assert bot.stay_awake is False and power.awake == []


# --- Uyku ve offset onayı -----------------------------------------------------------------

def test_sleep_confirms_offset_before_suspending():
    bot, client, power = make_bot([[msg(41, "/uyku")]])
    bot.poll_once()
    assert power.calls == ["sleep"]
    # Uyumadan önce offset=42 ile onay isteği gitmiş olmalı (yoksa uyanınca /uyku tekrar gelir).
    assert (42, 0, 1) in client.get_updates_calls
    assert any("Uykuya" in t for t in texts(client))


def test_sleep_aborts_if_offset_cannot_be_confirmed():
    bot, client, power = make_bot([[msg(41, "/uyku")]])
    original = client.get_updates

    def flaky(offset, timeout_s=30, limit=100):
        if timeout_s == 0:
            raise NetworkError("yok")
        return original(offset, timeout_s, limit)

    client.get_updates = flaky
    bot.poll_once()
    assert power.calls == []
    assert any("uygulanmadı" in t for t in texts(client))


def test_remaining_batch_is_not_skipped_after_power_action():
    bot, client, power = make_bot([[msg(1, "/uyku"), msg(2, "/durum")]])
    bot.poll_once()
    # /durum aynı partide işlenmemeli; offset onu kapsamamalı ki tekrar gelsin.
    assert "DURUM" not in texts(client)
    assert bot.offset == 2


def test_sleep_releases_stay_awake_and_runs_hook():
    bot, client, power = make_bot([[msg(1, "/uyandir")], [msg(2, "/uyku")]])
    hooks = []
    bot.before_sleep = lambda: hooks.append("arm")
    bot.poll_once()
    assert bot.stay_awake is True and power.awake == [True]
    bot.poll_once()
    assert bot.stay_awake is False and power.awake == [True, False]
    assert hooks == ["arm"] and power.calls == ["sleep"]


def test_sleep_message_mentions_patrol_interval():
    bot, client, power = make_bot([[msg(1, "/uyku")]], patrol_min=45)
    bot.poll_once()
    assert any("45 dk" in t for t in texts(client))


def test_hibernate_runs_disarm_hook():
    bot, client, power = make_bot([[msg(1, "🛌 Hazırda Beklet")]])
    hooks = []
    bot.before_hibernate = lambda: hooks.append("disarm")
    bot.poll_once()
    assert power.calls == ["hibernate"] and hooks == ["disarm"]


def test_stale_power_command_is_skipped():
    bot, client, power = make_bot([[msg(1, "/uyku", age=3600)]])
    bot.poll_once()
    assert power.calls == []
    assert any("güvenlik için uygulanmadı" in t for t in texts(client))


def test_stale_status_is_still_answered():
    bot, client, power = make_bot([[msg(1, "/durum", age=3600)]])
    bot.poll_once()
    assert texts(client)[-1].startswith("DURUM")


def test_sleep_asks_confirmation_when_someone_is_using_pc():
    bot, client, power = make_bot([[msg(1, "/uyku")]], idle=10)
    bot.poll_once()
    assert power.calls == []
    _, text, markup = client.sent[-1]
    assert "biri başında olabilir" in text
    assert markup["inline_keyboard"][0][0]["callback_data"] == "ok:uyku"


# --- Uyandır / açık kal -------------------------------------------------------------------

def test_wake_request_one_hour_old_is_still_honored():
    # Nöbet modunda /uyandir saatlerce bekleyebilir; eski diye atlanmamalı.
    bot, client, power = make_bot([[msg(1, "☀️ Uyandır", age=3500)]])
    bot.poll_once()
    assert bot.stay_awake is True and power.awake == [True]


def test_wake_reply_during_patrol_check():
    bot, client, power = make_bot([[msg(1, "/uyandir")]])
    bot.patrol_check_active = True
    bot.poll_once()
    assert "Uyandım" in texts(client)[-1]


def test_status_during_patrol_check_explains_it_will_sleep_again():
    bot, client, power = make_bot([[msg(1, "/durum")]])
    bot.patrol_check_active = True
    bot.poll_once()
    assert "birazdan tekrar uyuyacağım" in texts(client)[-1]


def test_poll_records_completion_only_for_full_batches():
    bot, client, power = make_bot([[msg(1, "/durum")], [msg(2, "/uyku")]])
    bot.poll_once()
    assert bot.last_poll_started_at == NOW
    bot.last_poll_started_at = 0.0
    bot.poll_once()  # güç işlemiyle erken dönen parti "tamamlandı" sayılmaz
    assert bot.last_poll_started_at == 0.0


# --- Kapat / yeniden başlat onayı ---------------------------------------------------------

def test_shutdown_requires_confirmation():
    bot, client, power = make_bot([[msg(1, "/kapat")], [callback(2, "ok:kapat")]])
    bot.poll_once()
    assert power.calls == []
    bot.poll_once()
    assert power.calls == [("shutdown", 30)]


def test_restart_with_custom_delay():
    bot, client, power = make_bot([[callback(1, "ok:yeniden")]], delay=5)
    bot.poll_once()
    assert power.calls == [("restart", 5)]


def test_confirmation_cancel():
    bot, client, power = make_bot([[callback(1, "no")]])
    bot.poll_once()
    assert power.calls == []
    assert client.edited[-1][2] == "✖️ Vazgeçildi."


def test_expired_confirmation_is_rejected():
    bot, client, power = make_bot([[callback(1, "ok:kapat", prompt_age=3600)]])
    bot.poll_once()
    assert power.calls == []
    assert "süresi doldu" in client.edited[-1][2]


def test_confirmation_button_works_only_once():
    bot, client, power = make_bot([[callback(1, "ok:kapat")], [callback(2, "ok:kapat")]])
    bot.poll_once()
    bot.poll_once()
    assert power.calls == [("shutdown", 30)]


def test_unknown_callback_data_does_nothing():
    bot, client, power = make_bot([[callback(1, "ok:format_c")]])
    bot.poll_once()
    assert power.calls == []


# --- Diğer komutlar -----------------------------------------------------------------------

def test_lock_runs_immediately():
    bot, client, power = make_bot([[msg(1, "/kilitle")]])
    bot.poll_once()
    assert power.calls == ["lock"]


def test_lock_without_session_explains_instead_of_failing():
    bot, client, power = make_bot([[msg(1, "/kilitle")]])
    bot.session_less = True
    bot.poll_once()
    assert power.calls == []
    assert "giriş ekranında" in texts(client)[-1]


def test_lock_failure_is_reported():
    bot, client, power = make_bot([[msg(1, "/kilitle")]])

    def fail():
        raise RuntimeError("LockWorkStation başarısız")

    power.lock = fail
    bot.poll_once()
    assert "Kilitlenemedi" in texts(client)[-1]


def test_confirm_processed_acknowledges_handled_messages():
    bot, client, power = make_bot([[msg(7, "/durum")]])
    bot.poll_once()
    client.get_updates_calls.clear()
    bot.confirm_processed()
    assert client.get_updates_calls == [(8, 0, 1)]


def test_confirm_processed_without_messages_does_nothing():
    bot, client, power = make_bot()
    bot.confirm_processed()
    assert client.get_updates_calls == []


def test_cancel_shutdown():
    bot, client, power = make_bot([[msg(1, "/iptal")]])
    bot.poll_once()
    assert power.calls == ["cancel"]
    assert "iptal edildi" in texts(client)[-1]


def test_start_shows_keyboard_with_wake_button():
    bot, client, power = make_bot([[msg(1, "/start")]])
    bot.poll_once()
    assert client.sent[-1][2] == KEYBOARD
    assert "☀️ Uyandır" in str(KEYBOARD)


def test_handler_exception_does_not_stop_batch():
    bot, client, power = make_bot([[msg(1, "/durum"), msg(2, "/kilitle")]])
    bot.status_fn = lambda: 1 / 0
    bot.poll_once()
    assert power.calls == ["lock"]
    assert bot.offset == 3


# --- Uyanma algılama ----------------------------------------------------------------------

def test_resume_detection_flags_clock_jump():
    times = iter([0.0, 5.0, 10.0, 3610.0, 3615.0])
    stop = threading.Event()

    def clock():
        try:
            return next(times)
        except StopIteration:
            stop.set()
            return 3620.0

    watcher = ResumeWatcher(lambda gap: None, stop, interval_s=0.001, gap_s=30, clock=clock)
    watcher.detect_loop()
    assert watcher.pending.is_set()
    assert watcher.last_gap == 3600.0


def test_resume_worker_runs_handler_once_per_flag():
    stop = threading.Event()
    gaps = []

    def on_resume(gap):
        gaps.append(gap)
        stop.set()

    watcher = ResumeWatcher(on_resume, stop)
    watcher.last_gap = 42.0
    watcher.pending.set()
    watcher.work_loop()
    assert gaps == [42.0] and not watcher.pending.is_set()


def test_sleep_message_mentions_quiet_hours():
    bot, client, power = make_bot([[msg(1, "/uyku")]])
    bot.poll_once()
    assert any("21:00–09:00" in t for t in texts(client))
