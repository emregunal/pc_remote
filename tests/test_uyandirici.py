import importlib.util
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parent.parent / "uyandirici" / "uyandirici.py"
_spec = importlib.util.spec_from_file_location("uyandirici", _path)
uy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uy)

NOW = 1_700_000_000.0
OWNER = 111


def test_magic_packet_layout():
    packet = uy.magic_packet("12:34:56:78:9A:BC")
    assert len(packet) == 102
    assert packet[:6] == b"\xff" * 6
    assert packet[6:12] == bytes.fromhex("123456789ABC")
    assert packet[6:] == bytes.fromhex("123456789ABC") * 16


@pytest.mark.parametrize("mac", ["12-34-56-78-9A-BC", "123456789abc", "12:34:56:78:9a:bc"])
def test_parse_mac_formats(mac):
    assert uy.parse_mac(mac) == bytes.fromhex("123456789ABC")


@pytest.mark.parametrize("mac", ["", "12:34:56", "zz:zz:zz:zz:zz:zz"])
def test_parse_mac_rejects_invalid(mac):
    with pytest.raises(ValueError):
        uy.parse_mac(mac)


def make_waker(sent_box):
    cfg = {"token": "1:x", "allowed": {OWNER}, "mac": "12:34:56:78:9A:BC",
           "broadcasts": ["192.168.1.255"], "max_age": 300}

    def fake_send(mac, broadcasts):
        sent_box.append((mac, broadcasts))
        return 6

    waker = uy.Waker(cfg, send_wol_fn=fake_send, clock=lambda: NOW)
    waker.replies = []
    waker.reply = lambda chat_id, text, markup=None: waker.replies.append(text)
    return waker


def update(text, user=OWNER, age=0):
    return {"update_id": 1, "message": {"date": int(NOW - age), "from": {"id": user},
                                         "chat": {"id": user, "type": "private"}, "text": text}}


def test_wake_command_sends_packet():
    sent = []
    waker = make_waker(sent)
    waker.handle(update("☀️ Uyandır"))
    assert sent == [("12:34:56:78:9A:BC", ["192.168.1.255"])]
    assert "gönderildi" in waker.replies[-1]


def test_stranger_cannot_wake():
    sent = []
    waker = make_waker(sent)
    waker.handle(update("/uyandir", user=999))
    assert sent == [] and waker.replies == []


def test_stale_wake_is_skipped():
    sent = []
    waker = make_waker(sent)
    waker.handle(update("/uyandir", age=3600))
    assert sent == []


def test_send_wol_real_socket_to_localhost():
    # Gerçek soket ile loopback'e gönderim (ağa bir şey çıkmaz).
    assert uy.send_wol("12:34:56:78:9A:BC", ["127.0.0.1"], repeat=1) == 2
