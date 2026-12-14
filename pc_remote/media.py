"""Video ve ses: oynat/durdur, ileri/geri sar, ses düzeyi, ekran görüntüsü (Windows).

Oynatma için Windows'un medya oturumları kullanılır. Tarayıcı, Spotify, Filmler ve TV gibi
uygulamalar "şu an ne çalıyor" bilgisini Windows'a bildirir (ses tuşuna basınca çıkan küçük kutu).
Bu yol klavye tuşu göndermekten iyidir: oynat ve durdur ayrı ayrı yapılabilir, ekran kilitliyken
de çalışır ve neyin oynadığı okunabilir. Kendini bildirmeyen programlar için klavyedeki medya
tuşuna basılmış gibi yapılır.

Ses düzeyi, Windows'un ses API'siyle (Core Audio) varsayılan ses çıkışında ayarlanır.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import struct
import uuid
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

# Komut sonuçları
OK = "ok"              # yapıldı
ALREADY = "already"    # zaten öyleydi (ör. oynarken Oynat)
NOTHING = "nothing"    # oynatılan bir şey yok
KEY = "key"            # medya oturumu yok, klavyedeki medya tuşuna basıldı
FAILED = "failed"      # uygulama kabul etmedi ya da desteklemiyor

PLAYING = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING
_TIMEOUT_S = 5.0

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3


class MediaError(Exception):
    pass


@dataclass(frozen=True)
class NowPlaying:
    app: str
    title: str
    artist: str
    playing: bool
    position_s: float | None = None
    duration_s: float | None = None


@dataclass(frozen=True)
class Volume:
    level: int  # 0–100
    muted: bool
    device: str | None = None


# --- Medya oturumları -------------------------------------------------------------------

_APP_NAMES = {
    "chrome": "Chrome",
    "msedge": "Edge",
    "microsoftedge": "Edge",
    "308046b0af4a39cb": "Firefox",
    "firefox": "Firefox",
    "opera": "Opera",
    "brave": "Brave",
    "spotify": "Spotify",
    "vlc": "VLC",
    "microsoft.zunevideo": "Filmler ve TV",
    "microsoft.zunemusic": "Medya Oynatıcı",
}


def app_name(aumid: str) -> str:
    """Uygulama kimliğinden okunur ad: 'chrome.exe' → 'Chrome'."""
    key = (aumid or "").split("!", 1)[0].split("_", 1)[0].lower().removesuffix(".exe")
    for prefix, name in _APP_NAMES.items():
        if key.startswith(prefix):
            return name
    return key.rsplit(".", 1)[-1].capitalize() if key else "bilinmeyen uygulama"


def is_playing(session: Any) -> bool:
    return int(session.get_playback_info().playback_status) == PLAYING


def target_session(current: Any, sessions: list[Any]) -> Any:
    """Komutun gideceği oturum: oynayan varsa o (Windows'un 'şu anki' dediği öncelikli),
    yoksa şu anki, o da yoksa ilki."""
    if current is not None and is_playing(current):
        return current
    for session in sessions:
        if is_playing(session):
            return session
    return current if current is not None else (sessions[0] if sessions else None)


def timeline(session: Any, now: datetime | None = None) -> tuple[float | None, float | None, float]:
    """(konum sn, süre sn, başlangıç sn). Konum, son güncellemeden bu yana geçen süre eklenerek
    tahmin edilir: tarayıcılar konumu yalnızca oynat/durdur gibi anlarda bildirir."""
    tl = session.get_timeline_properties()
    start = tl.start_time.total_seconds()
    duration = tl.end_time.total_seconds() - start
    if duration <= 0:
        return None, None, start
    position = tl.position.total_seconds() - start
    updated = tl.last_updated_time
    if is_playing(session) and updated is not None:
        elapsed = ((now or datetime.now(timezone.utc)) - updated).total_seconds()
        if 0 <= elapsed < 24 * 3600:  # hiç güncellenmemişse 1601 yılı gelir
            position += elapsed
    return min(max(position, 0.0), duration), duration, start


def press_key(vk: int) -> None:
    """Klavyedeki medya tuşuna basılmış gibi yapar (ekran kilitliyken etkisizdir)."""
    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


async def _media_info(current: Any, sessions: list[Any]) -> NowPlaying | None:
    session = target_session(current, sessions)
    if session is None:
        return None
    try:
        props = await session.try_get_media_properties_async()
        title, artist = props.title or "", props.artist or ""
    except Exception:  # bazı uygulamalar bilgi vermez
        title, artist = "", ""
    position, duration, _ = timeline(session)
    return NowPlaying(app_name(session.source_app_user_model_id), title, artist,
                      is_playing(session), position, duration)


async def _play(current: Any, sessions: list[Any]) -> str:
    if not sessions:
        press_key(VK_MEDIA_PLAY_PAUSE)
        return KEY
    if any(is_playing(s) for s in sessions):
        return ALREADY
    session = target_session(current, sessions)
    return OK if await session.try_play_async() else FAILED


async def _pause(current: Any, sessions: list[Any]) -> str:
    if not sessions:
        press_key(VK_MEDIA_PLAY_PAUSE)
        return KEY
    playing = [s for s in sessions if is_playing(s)]
    if not playing:
        return ALREADY
    # Hepsini durdur: "durdur" diyen kişi sessizlik ister, hangi sekmenin çaldığını bilmeyebilir.
    results = [await s.try_pause_async() for s in playing]
    return OK if any(results) else FAILED


async def _skip(current: Any, sessions: list[Any], forward: bool) -> str:
    if not sessions:
        press_key(VK_MEDIA_NEXT_TRACK if forward else VK_MEDIA_PREV_TRACK)
        return KEY
    session = target_session(current, sessions)
    done = await (session.try_skip_next_async() if forward else session.try_skip_previous_async())
    return OK if done else FAILED


async def _seek(current: Any, sessions: list[Any], delta_s: float) -> str:
    session = target_session(current, sessions)
    if session is None:
        return NOTHING
    if not session.get_playback_info().controls.is_playback_position_enabled:
        return FAILED
    position, duration, start = timeline(session)
    if position is None or duration is None:
        return FAILED
    target = min(max(position + delta_s, 0.0), max(duration - 1.0, 0.0)) + start
    done = await session.try_change_playback_position_async(int(target * 10_000_000))
    return OK if done else FAILED


async def _pause_all(current: Any, sessions: list[Any]) -> int:
    playing = [s for s in sessions if is_playing(s)]
    for session in playing:
        await session.try_pause_async()
    return len(playing)


def _with_sessions(fn: Callable[..., Awaitable[Any]], *args: Any) -> Any:
    """Windows'un medya oturumlarını alıp `fn(current, sessions, *args)` çalıştırır."""

    async def go() -> Any:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )

        manager = await Manager.request_async()
        return await fn(manager.get_current_session(), list(manager.get_sessions()), *args)

    async def with_timeout() -> Any:
        return await asyncio.wait_for(go(), _TIMEOUT_S)

    try:
        return asyncio.run(with_timeout())
    except asyncio.TimeoutError:
        raise MediaError("Windows medya servisi cevap vermedi.") from None
    except ImportError:
        raise MediaError("winrt paketleri kurulu değil: pip install -r requirements.txt") from None


def now_playing() -> NowPlaying | None:
    return _with_sessions(_media_info)


def play() -> str:
    return _with_sessions(_play)


def pause() -> str:
    return _with_sessions(_pause)


def next_track() -> str:
    return _with_sessions(_skip, True)


def previous_track() -> str:
    return _with_sessions(_skip, False)


def seek(delta_s: float) -> str:
    return _with_sessions(_seek, delta_s)


def pause_all() -> int:
    """Oynayan her şeyi durdurur (tuşa basmaz). Uyumadan önce çağrılır: yoksa uyanınca, nöbet
    kontrolünde bile, video kaldığı yerden sesli devam eder."""
    return _with_sessions(_pause_all)


# --- Ses düzeyi (Core Audio, COM) ---------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", wintypes.USHORT), ("r1", wintypes.WORD), ("r2", wintypes.WORD),
                ("r3", wintypes.WORD), ("ptr", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


_CLSID_MMDeviceEnumerator = _GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_IAudioEndpointVolume = _GUID.of("5CDF2C82-841E-4546-9722-0CF74078229A")
_PKEY_Device_FriendlyName = _PROPERTYKEY(_GUID.of("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
_CLSCTX_ALL = 0x17
_E_RENDER, _E_MULTIMEDIA = 0, 1
_VT_LPWSTR = 31
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106: iş parçacığı başka kipte açılmış, sorun değil


def _method(obj: ctypes.c_void_p, index: int, *argtypes: Any) -> Callable[..., Any]:
    """COM arayüzünün `index`. yöntemi. HRESULT hata ise OSError fırlatır."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    func = proto(vtable[index])
    return lambda *args: func(obj, *args)


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])(obj)


def _with_endpoint(fn: Callable[[ctypes.c_void_p, ctypes.c_void_p], Any]) -> Any:
    """Varsayılan ses çıkışının (IMMDevice) ve ses ayarının (IAudioEndpointVolume) üzerinde çalışır."""
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    if hr < 0 and hr != _RPC_E_CHANGED_MODE:
        raise MediaError(f"COM başlatılamadı (0x{hr & 0xFFFFFFFF:08X})")
    enumerator, device, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        ole32.CoCreateInstance.restype = ctypes.HRESULT
        ole32.CoCreateInstance(ctypes.byref(_CLSID_MMDeviceEnumerator), None, _CLSCTX_ALL,
                               ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enumerator))
        _method(enumerator, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            _E_RENDER, _E_MULTIMEDIA, ctypes.byref(device))
        _method(device, 3, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(_IID_IAudioEndpointVolume), _CLSCTX_ALL, None, ctypes.byref(volume))
        return fn(device, volume)
    except OSError as exc:
        raise MediaError(f"Ses ayarına ulaşılamadı ({exc}). Ses çıkışı (hoparlör) bağlı mı?") from None
    finally:
        for obj in (volume, device, enumerator):
            _release(obj)
        if hr >= 0:
            ole32.CoUninitialize()


def _device_name(device: ctypes.c_void_p) -> str | None:
    store = ctypes.c_void_p()
    value = _PROPVARIANT()
    try:
        _method(device, 4, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(0, ctypes.byref(store))
        _method(store, 5, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(
            ctypes.byref(_PKEY_Device_FriendlyName), ctypes.byref(value))
        return ctypes.wstring_at(value.ptr) if value.vt == _VT_LPWSTR and value.ptr else None
    except OSError:
        return None
    finally:
        ctypes.WinDLL("ole32").PropVariantClear(ctypes.byref(value))
        _release(store)


def _read_volume(device: ctypes.c_void_p, volume: ctypes.c_void_p) -> Volume:
    level, muted = ctypes.c_float(), wintypes.BOOL()
    _method(volume, 9, ctypes.POINTER(ctypes.c_float))(ctypes.byref(level))
    _method(volume, 15, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(muted))
    return Volume(round(level.value * 100), bool(muted.value), _device_name(device))


def get_volume() -> Volume:
    return _with_endpoint(_read_volume)


def set_volume(level: int) -> Volume:
    """Ses düzeyini 0–100 arasına ayarlar. Sessizdeyse sessiz kalır."""
    level = min(100, max(0, int(level)))

    def apply(device: ctypes.c_void_p, volume: ctypes.c_void_p) -> Volume:
        _method(volume, 7, ctypes.c_float, ctypes.c_void_p)(level / 100, None)
        return _read_volume(device, volume)

    return _with_endpoint(apply)


def set_mute(muted: bool) -> Volume:
    def apply(device: ctypes.c_void_p, volume: ctypes.c_void_p) -> Volume:
        _method(volume, 14, wintypes.BOOL, ctypes.c_void_p)(bool(muted), None)
        return _read_volume(device, volume)

    return _with_endpoint(apply)


# --- Ekran görüntüsü ------------------------------------------------------------------------

# Telegram fotoğrafları en fazla 2560 piksele küçültür; daha büyüğünü göndermek boşuna yavaş.
MAX_SIDE = 2560
# Görüntünün bu kadarı siyahsa büyük ihtimalle korumalı video (Netflix, HBO...) ya da kapalı ekran.
MOSTLY_BLACK = 0.97


@dataclass(frozen=True)
class Shot:
    png: bytes
    width: int
    height: int
    mostly_black: bool


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


def _gdi() -> tuple[Any, Any]:
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    H = ctypes.c_void_p
    for func, res, args in (
        (user32.GetDC, H, [H]),
        (user32.ReleaseDC, ctypes.c_int, [H, H]),
        (user32.SetThreadDpiAwarenessContext, H, [H]),
        (user32.EnumDisplayMonitors, wintypes.BOOL, [H, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM]),
        (gdi32.CreateCompatibleDC, H, [H]),
        (gdi32.CreateCompatibleBitmap, H, [H, ctypes.c_int, ctypes.c_int]),
        (gdi32.SelectObject, H, [H, H]),
        (gdi32.BitBlt, wintypes.BOOL, [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       H, ctypes.c_int, ctypes.c_int, wintypes.DWORD]),
        (gdi32.GetDIBits, ctypes.c_int, [H, H, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                         ctypes.c_void_p, wintypes.UINT]),
        (gdi32.DeleteObject, wintypes.BOOL, [H]),
        (gdi32.DeleteDC, wintypes.BOOL, [H]),
    ):
        func.restype, func.argtypes = res, args
    return user32, gdi32


def _monitors(user32: Any) -> list[tuple[int, int, int, int]]:
    """Her ekranın (sol, üst, genişlik, yükseklik) dikdörtgeni, soldan sağa."""
    rects: list[tuple[int, int, int, int]] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def collect(_monitor: Any, _dc: Any, rect: Any, _data: Any) -> bool:
        r = rect.contents
        rects.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    callback = proto(collect)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    return sorted(rects)


def _grab(user32: Any, gdi32: Any, screen: Any, x: int, y: int, w: int, h: int) -> bytes:
    """Ekranın bir dikdörtgenini BGRA olarak okur (yukarıdan aşağı satırlar)."""
    mem = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, w, h)
    try:
        if not (mem and bitmap):
            raise MediaError("Ekran görüntüsü için bellek ayrılamadı.")
        old = gdi32.SelectObject(mem, bitmap)
        SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
        copied = gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, SRCCOPY | CAPTUREBLT)
        gdi32.SelectObject(mem, old)
        if not copied:
            raise MediaError("Ekran okunamadı. Ekran kilitliyse görüntü alınamaz.")
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if gdi32.GetDIBits(mem, bitmap, 0, h, buf, ctypes.byref(header), 0) != h:
            raise MediaError("Ekran görüntüsü okunamadı.")
        return buf.raw
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem:
            gdi32.DeleteDC(mem)


def bgra_to_rgb_rows(bgra: bytes, w: int, h: int, step: int = 1) -> tuple[list[bytes], int, int]:
    """BGRA pikselleri RGB satırlarına çevirir; step>1 ise her `step`. pikseli alarak küçültür."""
    stride = w * 4
    out_w = (w + step - 1) // step
    rows = []
    for top in range(0, h, step):
        line = bgra[top * stride:(top + 1) * stride]
        rgb = bytearray(out_w * 3)
        rgb[0::3] = line[2::4 * step]
        rgb[1::3] = line[1::4 * step]
        rgb[2::3] = line[0::4 * step]
        rows.append(bytes(rgb))
    return rows, out_w, len(rows)


def encode_png(rows: list[bytes], w: int, h: int) -> bytes:
    """RGB satırlarından PNG (ek kütüphane gerektirmez)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + row for row in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def black_share(rows: list[bytes]) -> float:
    """Sıfır baytların oranı: siyah piksel oranına yakın ve hızlı."""
    total = sum(len(row) for row in rows)
    return sum(row.count(0) for row in rows) / total if total else 1.0


def to_shot(bgra: bytes, w: int, h: int) -> Shot:
    step = max(1, -(-max(w, h) // MAX_SIDE))  # yukarı yuvarlanmış bölme
    rows, out_w, out_h = bgra_to_rgb_rows(bgra, w, h, step)
    return Shot(encode_png(rows, out_w, out_h), out_w, out_h, black_share(rows) >= MOSTLY_BLACK)


def screenshots() -> list[Shot]:
    """Her ekranın görüntüsü ayrı ayrı (soldan sağa). Kilitliyken alınamaz."""
    user32, gdi32 = _gdi()
    # Ölçeklendirme (%125, %150) açıksa gerçek çözünürlüğü görmek için bu iş parçacığı DPI'a duyarlı olsun.
    old_ctx = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    screen = user32.GetDC(None)
    try:
        if not screen:
            raise MediaError("Ekrana ulaşılamadı.")
        rects = _monitors(user32) or [(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))]
        return [to_shot(_grab(user32, gdi32, screen, x, y, w, h), w, h) for x, y, w, h in rects if w > 0 and h > 0]
    finally:
        if screen:
            user32.ReleaseDC(None, screen)
        if old_ctx:
            user32.SetThreadDpiAwarenessContext(old_ctx)
