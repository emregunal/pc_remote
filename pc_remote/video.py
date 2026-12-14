"""🎬 Video bölümü: Telegram'daki kumanda paneli ve video/ses komutları.

Panel tek bir mesajdır. Altındaki bir butona basınca işlem yapılır, mesaj yeni durumla
güncellenir ve telefonda üstte kısa bir sonuç yazısı belirir. Windows tarafı media.py'de.
"""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Protocol

from .media import ALREADY, FAILED, KEY, NOTHING, OK, NowPlaying, Shot, Volume
from .system_info import format_duration

SEEK_S = 10
VOLUME_STEP = 10
MAX_TIMER_MIN = 12 * 60


class Media(Protocol):
    def now_playing(self) -> NowPlaying | None: ...
    def play(self) -> str: ...
    def pause(self) -> str: ...
    def next_track(self) -> str: ...
    def previous_track(self) -> str: ...
    def seek(self, delta_s: float) -> str: ...
    def pause_all(self) -> int: ...
    def get_volume(self) -> Volume: ...
    def set_volume(self, level: int) -> Volume: ...
    def set_mute(self, muted: bool) -> Volume: ...
    def screenshots(self) -> list[Shot]: ...


# Yazılı komut -> panel işlemi
TEXT_ACTIONS = {
    "oynat": "play",
    "durdur": "pause",
    "sonraki": "next",
    "onceki": "prev",
    "ileri": "fwd",
    "geri": "back",
    "sessiz": "mutetoggle",
}

_KEY_TEXT = "⏯ Oynat/durdur tuşuna basıldı (oynatan uygulama Windows'a kendini bildirmiyor)"
_RESULTS = {
    "play": {OK: "▶️ Oynatılıyor", ALREADY: "▶️ Zaten oynuyor", KEY: _KEY_TEXT,
             FAILED: "⚠️ Uygulama oynatmayı kabul etmedi"},
    "pause": {OK: "⏸ Durduruldu", ALREADY: "⏸ Zaten durmuş", KEY: _KEY_TEXT,
              FAILED: "⚠️ Uygulama durdurmayı kabul etmedi"},
    "next": {OK: "⏭ Sonrakine geçildi", KEY: "⏭ Sonraki tuşuna basıldı",
             FAILED: "Bu uygulamada sonrakine geçilemiyor"},
    "prev": {OK: "⏮ Öncekine geçildi", KEY: "⏮ Önceki tuşuna basıldı",
             FAILED: "Bu uygulamada öncekine geçilemiyor"},
    "seek": {NOTHING: "Oynatılan bir şey yok",
             FAILED: "Bu uygulama ileri/geri sarmayı desteklemiyor"},
}


def run(media: Media, action: str, seconds: int = SEEK_S) -> str:
    """Panel butonunu ya da komutu uygular; kısa sonuç metni döner."""
    if action in ("fwd", "back"):
        result = media.seek(seconds if action == "fwd" else -seconds)
        if result == OK:
            return f"⏩ {seconds} sn ileri sarıldı" if action == "fwd" else f"⏪ {seconds} sn geri sarıldı"
        return _RESULTS["seek"].get(result, _RESULTS["seek"][FAILED])
    calls = {"play": media.play, "pause": media.pause, "next": media.next_track, "prev": media.previous_track}
    if action in calls:
        result = calls[action]()
        return _RESULTS[action].get(result, "Oynatılan bir şey yok" if result == NOTHING else "⚠️ Yapılamadı")
    return _volume(media, action)


def _volume(media: Media, action: str) -> str:
    current = media.get_volume()
    if action == "vup":
        if current.muted:  # "sesi aç" sessizdeyken önce sessizi kaldırır
            v = media.set_mute(False)
            if v.level == 0:
                v = media.set_volume(VOLUME_STEP)
            return f"🔈 Ses açıldı: %{v.level}"
        v = media.set_volume(current.level + VOLUME_STEP)
        return f"🔊 Ses %{v.level}" + (" (en yüksek)" if v.level >= 100 else "")
    if action == "vdown":
        v = media.set_volume(current.level - VOLUME_STEP)
        return f"🔉 Ses %{v.level}" + (" (sessizde)" if v.muted else "")
    if action == "mutetoggle":
        action = "unmute" if current.muted else "mute"
    if action == "mute":
        media.set_mute(True)
        return "🔇 Ses kapatıldı"
    if action == "unmute":
        v = media.set_mute(False)
        return f"🔈 Ses açıldı: %{v.level}"
    raise ValueError(action)


# --- Ayrıştırma -----------------------------------------------------------------------

def parse_minutes(arg: str) -> int | None:
    """'30' / '30dk' -> 30, '1,5sa' / '2 saat' -> 90 / 120. Anlaşılmazsa None."""
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(dk|dakika|d|sa|saat|s)?", arg.strip().lower())
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    return round(value * 60 if match.group(2) in ("sa", "saat", "s") else value)


def parse_volume(arg: str, current: int) -> int | None:
    """'40' / '%40' -> 40, '+' / '-' -> 10 aç/kıs, '+5' -> 5 aç. 0–100 dışı ya da anlaşılmazsa None."""
    text = arg.strip().replace("%", "").replace(" ", "")
    if text in ("+", "-"):
        text += str(VOLUME_STEP)
    match = re.fullmatch(r"([+-]?)(\d{1,3})", text)
    if not match:
        return None
    sign, number = match.group(1), int(match.group(2))
    if not sign:
        return number if number <= 100 else None
    return min(100, max(0, current + number if sign == "+" else current - number))


def parse_seconds(arg: str, default: int = SEEK_S) -> int | None:
    """'/ileri 30' -> 30 sn. Boşsa varsayılan."""
    text = arg.strip().lower().removesuffix("sn").strip()
    if not text:
        return default
    return int(text) if text.isdigit() and 0 < int(text) <= 3600 else None


# --- Görünüm --------------------------------------------------------------------------

def clock_text(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def describe(np: NowPlaying | None) -> list[str]:
    if np is None:
        return ["Şu an oynatılan bir video ya da müzik yok."]
    head = f"{'▶️' if np.playing else '⏸'} <b>{html.escape(np.title) or 'adsız'}</b>"
    if np.artist:
        head += f" — {html.escape(np.artist)}"
    sub = html.escape(np.app) + ("" if np.playing else " · durduruldu")
    if np.duration_s:
        sub += f" · {clock_text(np.position_s or 0)} / {clock_text(np.duration_s)}"
    return [head, sub]


def volume_line(v: Volume) -> str:
    line = f"🔇 Ses kapalı (%{v.level})" if v.muted else f"🔊 Ses %{v.level}"
    if v.device:
        line += f" · {html.escape(v.device)}"
    return line


def timer_line(timer_at: float, now: float) -> str:
    return (f"⏲️ {format_duration(max(60.0, timer_at - now))} sonra uyuyacak "
            f"(saat {datetime.fromtimestamp(timer_at):%H:%M})")


def status_line(np: NowPlaying | None, v: Volume | None) -> str:
    """/durum için tek satır: ne oynuyor, ses kaç."""
    parts = []
    if np is not None:
        title = html.escape(np.title) or "adsız"
        parts.append(f"🎬 {'▶️' if np.playing else '⏸'} {title} ({html.escape(np.app)})")
    if v is not None:
        parts.append(f"🔇 Ses kapalı (%{v.level})" if v.muted else f"🔊 Ses %{v.level}")
    return " · ".join(parts)


def panel_text(media: Media, timer_at: float | None, now: float) -> tuple[str, bool]:
    """(panel metni, ses kapalı mı). Okunamayan kısım uyarı satırı olur, panel yine çıkar."""
    lines = ["🎬 <b>Video</b>", ""]
    try:
        lines += describe(media.now_playing())
    except Exception as exc:
        lines.append(f"⚠️ Oynatılan medya okunamadı: {html.escape(str(exc))}")
    muted = False
    try:
        volume = media.get_volume()
        muted = volume.muted
        lines.append(volume_line(volume))
    except Exception as exc:
        lines.append(f"⚠️ Ses düzeyi okunamadı: {html.escape(str(exc))}")
    if timer_at is not None:
        lines.append(timer_line(timer_at, now))
    # Saat her seferinde değişir: Telegram aynı metinle düzenlemeyi hata sayıyor.
    lines.append(f"<i>Son durum: {datetime.fromtimestamp(now):%H:%M:%S}</i>")
    return "\n".join(lines), muted


def _btn(text: str, action: str) -> dict:
    return {"text": text, "callback_data": f"v:{action}"}


def panel_markup(muted: bool) -> dict:
    mute = _btn("🔈 Sesi geri aç", "unmute") if muted else _btn("🔇 Sesi kapat", "mute")
    return {"inline_keyboard": [
        [_btn("▶️ Oynat", "play"), _btn("⏸ Durdur", "pause")],
        [_btn(f"⏪ {SEEK_S} sn", "back"), _btn(f"⏩ {SEEK_S} sn", "fwd")],
        [_btn("⏮ Önceki", "prev"), _btn("⏭ Sonraki", "next")],
        [_btn("🔉 Sesi kıs", "vdown"), _btn("🔊 Sesi aç", "vup")],
        [mute, _btn("📸 Ekran görüntüsü", "shot")],
        [_btn("⏲️ Uyku zamanlayıcı", "timer"), _btn("🔄 Yenile", "refresh")],
    ]}


TIMER_LABELS = {15: "15 dk", 30: "30 dk", 45: "45 dk", 60: "1 sa", 90: "1,5 sa", 120: "2 sa"}
TIMER_PROMPT = "⏲️ Ne kadar sonra uyusun? Uyumadan önce oynayan video durdurulur."


def timer_markup(active: bool) -> dict:
    choices = [_btn(label, f"t{minutes}") for minutes, label in TIMER_LABELS.items()]
    last = [_btn("‹ Geri", "refresh")]
    if active:
        last.insert(0, _btn("✖️ Zamanlayıcıyı kapat", "t0"))
    return {"inline_keyboard": [choices[:3], choices[3:], last]}
