"""Tek kopya kilidi ve oturumsuz kopyanın görevi devretmesi."""

import threading
import uuid
from types import SimpleNamespace

import pytest

from pc_remote import system_info
from pc_remote.__main__ import acquire_single_instance, stop_when_session_opens, wait_until


def _mutex_name():
    return f"Local\\PcRemoteTest-{uuid.uuid4()}"


# --- Tek kopya kilidi ---------------------------------------------------------------------

def test_second_copy_waits_until_first_one_exits():
    name = _mutex_name()
    held, release = threading.Event(), threading.Event()

    def first_copy():
        assert acquire_single_instance(name=name) is not None
        held.set()
        release.wait(5)
        # Kilidi bırakmadan biter, tıpkı kapanan bir işlem gibi (Windows: WAIT_ABANDONED).

    thread = threading.Thread(target=first_copy)
    thread.start()
    assert held.wait(5)
    assert acquire_single_instance(wait_s=0.2, name=name) is None
    threading.Timer(0.3, release.set).start()
    assert acquire_single_instance(wait_s=5, name=name) is not None
    thread.join()


def test_free_lock_is_taken_immediately():
    assert acquire_single_instance(name=_mutex_name()) is not None


# --- Bekleme yardımcısı -------------------------------------------------------------------

def test_wait_until_gives_up_after_timeout():
    now = {"t": 0.0}

    def wait(seconds):
        now["t"] += seconds

    assert wait_until(lambda: False, 60, every_s=5, clock=lambda: now["t"], wait=wait) is False
    assert now["t"] >= 60


def test_wait_until_returns_when_condition_holds():
    answers = iter([False, False, True])
    assert wait_until(lambda: next(answers), 60, every_s=0, wait=lambda s: None) is True


# --- Oturumsuz kopya ----------------------------------------------------------------------

def test_session_less_copy_stops_when_user_logs_in():
    stop = threading.Event()
    states = iter([False, False, True])
    stop_when_session_opens(stop, lambda: next(states), every_s=0.001)
    assert stop.is_set()


def test_session_watch_ends_when_bot_stops():
    stop = threading.Event()
    stop.set()
    stop_when_session_opens(stop, lambda: pytest.fail("bot durduysa oturuma bakılmamalı"), every_s=0.001)


def test_user_session_open_matches_user_name(monkeypatch):
    monkeypatch.setattr(system_info.psutil, "users", lambda: [SimpleNamespace(name="USER")])
    assert system_info.user_session_open("user") is True
    assert system_info.user_session_open("baskasi") is False


def test_user_session_open_is_false_when_sessions_cannot_be_read(monkeypatch):
    def unreadable():
        raise OSError("erişim yok")

    monkeypatch.setattr(system_info.psutil, "users", unreadable)
    assert system_info.user_session_open("user") is False


def test_status_without_session_skips_keyboard_info(monkeypatch):
    monkeypatch.setattr(system_info, "idle_seconds", lambda: pytest.fail("oturum yokken okunmamalı"))
    text = system_info.status_text(session_open=False)
    assert "Oturum açık değil" in text
    assert "klavye" not in text
