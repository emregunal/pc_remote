import pytest

from pc_remote.config import ConfigError, add_allowed_user, load_config, parse_env
from pc_remote.system_info import format_duration, parse_last_wake


def write(tmp_path, text):
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_env_handles_comments_and_quotes():
    values = parse_env('# yorum\nBOT_TOKEN="123:abc"\n\nALLOWED_USER_IDS = 1, 2\n')
    assert values == {"BOT_TOKEN": "123:abc", "ALLOWED_USER_IDS": "1, 2"}


def test_load_config(tmp_path):
    cfg = load_config(write(tmp_path, "BOT_TOKEN=123:abc\nALLOWED_USER_IDS=5,7\nSHUTDOWN_DELAY=0\n"))
    assert cfg.allowed_user_ids == {5, 7}
    assert cfg.shutdown_delay_s == 0
    assert cfg.max_command_age_s == 120


def test_auto_sleep_defaults_to_one_hour(tmp_path):
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\n")).idle_sleep_s == 3600
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\nOTOMATIK_UYKU_DK=0\n")).idle_sleep_s == 0
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\nOTOMATIK_UYKU_DK=90\n")).idle_sleep_s == 5400
    with pytest.raises(ConfigError, match="OTOMATIK_UYKU_DK"):
        load_config(write(tmp_path, "BOT_TOKEN=1:a\nOTOMATIK_UYKU_DK=5\n"))


def test_missing_token(tmp_path):
    with pytest.raises(ConfigError, match="BOT_TOKEN"):
        load_config(write(tmp_path, "BOT_TOKEN=\n"))


def test_bad_user_id(tmp_path):
    with pytest.raises(ConfigError, match="geçersiz"):
        load_config(write(tmp_path, "BOT_TOKEN=1:a\nALLOWED_USER_IDS=abc\n"))


def test_add_allowed_user_keeps_other_lines(tmp_path):
    path = write(tmp_path, "# not\nBOT_TOKEN=1:a\nALLOWED_USER_IDS=\nSHUTDOWN_DELAY=10\n")
    add_allowed_user(42, path)
    add_allowed_user(7, path)
    add_allowed_user(42, path)
    text = path.read_text(encoding="utf-8")
    assert "ALLOWED_USER_IDS=7,42" in text
    assert "# not" in text and "SHUTDOWN_DELAY=10" in text


def test_add_allowed_user_appends_when_missing(tmp_path):
    path = write(tmp_path, "BOT_TOKEN=1:a\n")
    add_allowed_user(9, path)
    assert load_config(path).allowed_user_ids == {9}


@pytest.mark.parametrize(
    "seconds, expected",
    [(5, "5 sn"), (125, "2 dk"), (3725, "1 sa 2 dk"), (90000, "1 gün 1 sa")],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


def test_parse_last_wake_device():
    out = """Wake History Count - 1
Wake History [0]
  Wake Source Count - 1
  Wake Source [0]
    Type: Device
    Instance Path: PCI\\VEN_10EC&DEV_8125
    Friendly Name: Realtek Gaming 2.5GbE Family Controller
    Description: Realtek Gaming 2.5GbE Family Controller
"""
    assert parse_last_wake(out) == "Realtek Gaming 2.5GbE Family Controller"


def test_parse_last_wake_empty():
    assert parse_last_wake("Wake History Count - 0\n") is None


def test_quiet_hours_default_and_override(tmp_path):
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\n")).patrol_quiet_hours == (21, 9)
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\nNOBET_SESSIZ_SAATLER=22-7\n")).patrol_quiet_hours == (22, 7)
    assert load_config(write(tmp_path, "BOT_TOKEN=1:a\nNOBET_SESSIZ_SAATLER=yok\n")).patrol_quiet_hours is None


@pytest.mark.parametrize("raw", ["21", "21-21", "25-9", "a-b"])
def test_bad_quiet_hours(tmp_path, raw):
    with pytest.raises(ConfigError, match="NOBET_SESSIZ_SAATLER"):
        load_config(write(tmp_path, f"BOT_TOKEN=1:a\nNOBET_SESSIZ_SAATLER={raw}\n"))
