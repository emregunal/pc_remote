"""Testler için sahte Telegram istemcisi, güç modülü ve zamanlayıcı."""

from pc_remote.bot import Bot
from pc_remote.config import Config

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

    def get_updates(self, offset, timeout_s=30, limit=100):
        self.get_updates_calls.append((offset, timeout_s, limit))
        if timeout_s == 0:
            return []
        return self.batches.pop(0) if self.batches else []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))
        return {}

    def edit_message_text(self, chat_id, message_id, text):
        self.edited.append((chat_id, message_id, text))
        return {}

    def answer_callback_query(self, callback_query_id, text=None):
        return True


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


def make_bot(batches=None, idle=3600.0, delay=30, patrol_min=60, clock=None, idle_sleep_min=60):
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
        clock=clock or (lambda: NOW),
        pause=lambda s: None,
    )
    return bot, client, power


def texts(client):
    return [t for _, t, _ in client.sent]
