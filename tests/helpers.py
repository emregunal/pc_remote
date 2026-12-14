"""Testler için sahte Telegram istemcisi, güç modülü ve zamanlayıcı."""

from pc_remote.bot import Bot
from pc_remote.config import Config
from pc_remote.media import ALREADY, OK, NowPlaying, Shot, Volume

OWNER = 111
STRANGER = 999
NOW = 1_700_000_000.0


class FakePower:
    def __init__(self):
        self.calls = []
        self.awake = []  # keep_awake çağrıları (True/False)
        self.requests = 0  # başka programların açık tutma istekleri (ES_* bayrakları)
        self.request_reads = []  # awake_requests çağrılarındaki release_own değerleri

    def sleep(self):
        self.calls.append("sleep")

    def hibernate(self):
        self.calls.append("hibernate")

    def lock(self):
        self.calls.append("lock")

    def shutdown(self, delay_s):
        self.calls.append(("shutdown", delay_s))

    def restart(self, delay_s):
        self.calls.append(("restart", delay_s))

    def cancel_shutdown(self):
        self.calls.append("cancel")
        return True

    def keep_awake(self, on):
        self.awake.append(on)

    def awake_requests(self, release_own=False):
        self.request_reads.append(release_own)
        return self.requests


class FakeClient:
    """getUpdates çağrılarını ve gönderilen mesajları kaydeder."""

    def __init__(self, batches=None):
        self.batches = list(batches or [])
        self.get_updates_calls = []
        self.sent = []
        self.edited = []
        self.answers = []  # (callback id, kısa yazı)
        self.photos = []  # (chat_id, png listesi, açıklama)
        self.fail_edit_with = None  # edit_message_text bu hatayı fırlatsın

    def get_updates(self, offset, timeout_s=30, limit=100):
        self.get_updates_calls.append((offset, timeout_s, limit))
        if timeout_s == 0:
            return []
        return self.batches.pop(0) if self.batches else []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return {}

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        if self.fail_edit_with:
            raise self.fail_edit_with
        self.edited.append((chat_id, message_id, text, reply_markup))
        return {}

    def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append((callback_query_id, text))
        return True

    def send_photos(self, chat_id, images, caption=""):
        self.photos.append((chat_id, images, caption))

    def send_chat_action(self, chat_id, action):
        return True


class FakeMedia:
    """Windows medya/ses modülünün yerine: çağrıları kaydeder, durumu bellekte tutar."""

    def __init__(self, playing=True, level=50, muted=False):
        self.calls = []
        self.np = NowPlaying("Chrome", "Dizi <1>", "", playing, 80.0, 3600.0)
        self.level, self.muted = level, muted
        self.seek_result = OK
        self.shots = [Shot(b"PNG1", 10, 10, False)]
        self.fail = None  # her çağrı bu hatayı fırlatsın

    def _call(self, name, *args):
        if self.fail:
            raise self.fail
        self.calls.append((name, *args) if args else name)

    def now_playing(self):
        self._call("now_playing")
        return self.np

    def play(self):
        self._call("play")
        if self.np and self.np.playing:
            return ALREADY
        self.np = self.np and NowPlaying(**{**self.np.__dict__, "playing": True})
        return OK

    def pause(self):
        self._call("pause")
        if self.np and not self.np.playing:
            return ALREADY
        self.np = self.np and NowPlaying(**{**self.np.__dict__, "playing": False})
        return OK

    def next_track(self):
        self._call("next")
        return OK

    def previous_track(self):
        self._call("prev")
        return OK

    def seek(self, delta_s):
        self._call("seek", delta_s)
        return self.seek_result

    def pause_all(self):
        self._call("pause_all")
        was = bool(self.np and self.np.playing)
        if was:
            self.np = NowPlaying(**{**self.np.__dict__, "playing": False})
        return int(was)

    def _volume(self):
        return Volume(self.level, self.muted, "Hoparlör")

    def get_volume(self):
        self._call("get_volume")
        return self._volume()

    def set_volume(self, level):
        self._call("set_volume", level)
        self.level = min(100, max(0, level))
        return self._volume()

    def set_mute(self, muted):
        self._call("set_mute", muted)
        self.muted = muted
        return self._volume()

    def screenshots(self):
        self._call("screenshots")
        return self.shots


class FakeTimer:
    def __init__(self, due_at=None):
        self.due_at = due_at
        self.cancelled = 0

    def arm_at(self, unix_time):
        self.due_at = unix_time

    def cancel(self):
        self.due_at = None
        self.cancelled += 1


class FakeClock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def msg(update_id, text, user=OWNER, age=0, chat_type="private", now=NOW):
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(now - age),
            "from": {"id": user},
            "chat": {"id": user, "type": chat_type},
            "text": text,
        },
    }


def callback(update_id, data, user=OWNER, prompt_age=0, message_id=500):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": user},
            "data": data,
            "message": {
                "message_id": message_id,
                "date": int(NOW - prompt_age),
                "chat": {"id": user, "type": "private"},
            },
        },
    }


def make_bot(batches=None, idle=3600.0, delay=30, patrol_min=60, clock=None, idle_sleep_min=60, media=None):
    """`idle`: klavye/fareden beri geçen sn ya da bunu döndüren fonksiyon."""
    cfg = Config(
        bot_token="1:x",
        allowed_user_ids=frozenset({OWNER}),
        shutdown_delay_s=delay,
        patrol_interval_s=patrol_min * 60,
        idle_sleep_s=idle_sleep_min * 60,
    )
    client = FakeClient(batches)
    power = FakePower()
    bot = Bot(
        cfg, client, power,
        status_fn=lambda: "DURUM",
        idle_fn=idle if callable(idle) else (lambda: idle),
        media=media if media is not None else FakeMedia(),
        clock=clock or (lambda: NOW),
        pause=lambda s: None,
    )
    return bot, client, power


def texts(client):
    return [t for _, t, _ in client.sent]
