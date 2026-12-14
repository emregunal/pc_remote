"""media.py: hangi oturuma gidileceği, konum tahmini, PNG kodlama (Windows'a dokunmadan)."""

import asyncio
import struct
import zlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from pc_remote import media
from pc_remote.media import ALREADY, FAILED, KEY, NOTHING, OK

NOW = datetime(2026, 12, 14, 20, 0, 0, tzinfo=timezone.utc)


class FakeSession:
    def __init__(self, app="Chrome", playing=False, position=60.0, duration=600.0, updated=NOW,
                 can_seek=True, accept=True):
        self.source_app_user_model_id = app
        self.playing = playing
        self.position, self.duration, self.updated = position, duration, updated
        self.can_seek, self.accept = can_seek, accept
        self.calls = []

    def get_playback_info(self):
        controls = SimpleNamespace(is_playback_position_enabled=self.can_seek)
        return SimpleNamespace(playback_status=4 if self.playing else 5, controls=controls)

    def get_timeline_properties(self):
        return SimpleNamespace(start_time=timedelta(0), end_time=timedelta(seconds=self.duration),
                               position=timedelta(seconds=self.position), last_updated_time=self.updated)

    async def _do(self, name, *args):
        self.calls.append((name, *args) if args else name)
        return self.accept

    def try_play_async(self):
        return self._do("play")

    def try_pause_async(self):
        return self._do("pause")

    def try_skip_next_async(self):
        return self._do("next")

    def try_skip_previous_async(self):
        return self._do("prev")

    def try_change_playback_position_async(self, ticks):
        return self._do("seek", ticks)


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("aumid, name", [
    ("Chrome", "Chrome"), ("chrome.exe", "Chrome"), ("MSEdge", "Edge"),
    ("308046B0AF4A39CB", "Firefox"), ("Spotify.exe", "Spotify"),
    ("Microsoft.ZuneVideo_8wekyb3d8bbwe!Microsoft.ZuneVideo", "Filmler ve TV"),
    ("", "bilinmeyen uygulama"),
])
def test_app_name(aumid, name):
    assert media.app_name(aumid) == name


def test_target_prefers_playing_session_over_current():
    paused, playing = FakeSession("A"), FakeSession("B", playing=True)
    assert media.target_session(paused, [paused, playing]) is playing
    assert media.target_session(paused, [paused]) is paused
    assert media.target_session(None, []) is None


def test_position_is_extrapolated_while_playing():
    s = FakeSession(playing=True, position=60, updated=NOW - timedelta(seconds=30))
    position, duration, _ = media.timeline(s, now=NOW)
    assert position == 90 and duration == 600


def test_position_is_not_extrapolated_when_paused_or_never_updated():
    paused = FakeSession(playing=False, updated=NOW - timedelta(seconds=30))
    assert media.timeline(paused, now=NOW)[0] == 60
    stale = FakeSession(playing=True, updated=datetime(1601, 1, 1, tzinfo=timezone.utc))
    assert media.timeline(stale, now=NOW)[0] == 60


def test_play_resumes_current_session():
    current = FakeSession()
    assert run(media._play(current, [current])) == OK and current.calls == ["play"]


def test_play_when_something_already_plays():
    assert run(media._play(None, [FakeSession(playing=True)])) == ALREADY


def test_pause_stops_every_playing_session():
    a, b, c = FakeSession(playing=True), FakeSession(playing=True), FakeSession()
    assert run(media._pause(a, [a, b, c])) == OK
    assert a.calls == ["pause"] and b.calls == ["pause"] and c.calls == []


def test_pause_when_nothing_plays():
    assert run(media._pause(None, [FakeSession()])) == ALREADY


def test_without_sessions_media_key_is_pressed(monkeypatch):
    pressed = []
    monkeypatch.setattr(media, "press_key", pressed.append)
    assert run(media._play(None, [])) == KEY
    assert run(media._skip(None, [], True)) == KEY
    assert pressed == [media.VK_MEDIA_PLAY_PAUSE, media.VK_MEDIA_NEXT_TRACK]


def test_seek_moves_relative_to_estimated_position():
    s = FakeSession(playing=False, position=100)
    assert run(media._seek(s, [s], 10)) == OK
    assert s.calls == [("seek", 110 * 10_000_000)]


def test_seek_is_clamped_to_start_and_end():
    s = FakeSession(position=5, duration=600)
    run(media._seek(s, [s], -60))
    run(media._seek(s, [s], 6000))
    assert s.calls == [("seek", 0), ("seek", 599 * 10_000_000)]


def test_seek_unsupported_or_nothing():
    s = FakeSession(can_seek=False)
    assert run(media._seek(s, [s], 10)) == FAILED
    assert run(media._seek(None, [], 10)) == NOTHING


def test_pause_all_counts_paused_players():
    a, b = FakeSession(playing=True), FakeSession()
    assert run(media._pause_all(a, [a, b])) == 1


def test_png_encoding_round_trip():
    # 2x2 BGRA: kırmızı, yeşil / mavi, beyaz
    bgra = bytes([0, 0, 255, 255, 0, 255, 0, 255, 255, 0, 0, 255, 255, 255, 255, 255])
    rows, w, h = media.bgra_to_rgb_rows(bgra, 2, 2)
    assert rows == [bytes([255, 0, 0, 0, 255, 0]), bytes([0, 0, 255, 255, 255, 255])]
    png = media.encode_png(rows, w, h)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", png[16:24]) == (2, 2)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41:41 + idat_len])
    assert raw == b"\x00" + rows[0] + b"\x00" + rows[1]


def test_downscale_takes_every_nth_pixel():
    w, h = 5, 3
    bgra = bytes(range(w * h * 4))
    rows, out_w, out_h = media.bgra_to_rgb_rows(bgra, w, h, step=2)
    assert (out_w, out_h) == (3, 2)
    first = bgra[0:4]
    assert rows[0][:3] == bytes([first[2], first[1], first[0]])


def test_big_screen_is_halved_and_black_screen_flagged():
    w, h = 3000, 4
    shot = media.to_shot(bytes(w * h * 4), w, h)
    assert (shot.width, shot.height) == (1500, 2) and shot.mostly_black


def test_multipart_body_parses_back():
    from email.parser import BytesParser

    from pc_remote.telegram import multipart

    body, ctype = multipart({"chat_id": 7, "media": [{"type": "photo", "media": "attach://ekran0"}],
                             "caption": None},
                            {"ekran0": ("ekran1.png", b"\x89PNG-bytes", "image/png")})
    message = BytesParser().parsebytes(f"Content-Type: {ctype}\r\n\r\n".encode() + body)
    parts = {p.get_param("name", header="content-disposition"): p for p in message.get_payload()}
    assert set(parts) == {"chat_id", "media", "ekran0"}  # None olan alan gönderilmez
    assert parts["chat_id"].get_payload() == "7"
    assert '"attach://ekran0"' in parts["media"].get_payload()
    assert parts["ekran0"].get_payload(decode=True) == b"\x89PNG-bytes"
    assert parts["ekran0"].get_filename() == "ekran1.png"
