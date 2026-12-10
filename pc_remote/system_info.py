"""Durum mesajı için sistem bilgileri."""

from __future__ import annotations

import ctypes
import getpass
import html
import re
import socket
import subprocess
import time
from ctypes import wintypes
from datetime import datetime

import psutil

from .power import run_quiet


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds() -> float | None:
    """Klavye/fareye en son dokunulmasından bu yana geçen süre (oturum içinde çalışırken)."""
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def user_session_open(user: str | None = None) -> bool:
    """Bu kullanıcının Windows oturumu açık mı (kilitli olsa bile)? Oturum açılmadan çalışan
    kopya, kullanıcının oturum açtığını buradan anlar. Okunamazsa False."""
    name = (user or getpass.getuser()).lower()
    try:
        return any((u.name or "").lower() == name for u in psutil.users())
    except Exception:
        return False


def last_wake_source() -> str | None:
    """`powercfg /lastwake` çıktısından okunabilir uyandırma kaynağı."""
    try:
        out = run_quiet(["powercfg", "/lastwake"]).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_last_wake(out or "")


def parse_last_wake(output: str) -> str | None:
    fields: dict[str, str] = {}
    for line in output.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep and value.strip():
            fields.setdefault(key.strip(), value.strip())
    if fields.get("Type") == "Fixed Feature":
        return "güç düğmesi"
    if fields.get("Type") == "Wake Timer":
        return "uyandırma zamanlayıcısı (nöbet)"
    for key in ("Friendly Name", "Description", "Owner", "Type"):
        if key in fields:
            return fields[key]
    match = re.search(r"Wake Source Count - (\d+)", output)
    if match and match.group(1) == "0":
        return "bilinmiyor"
    return None


RTCWAKE_GUID = "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d"


def wake_timers_allowed() -> bool | None:
    """Güç planında 'Uyandırma zamanlayıcılarına izin ver' (prizde) açık mı? Okunamazsa None."""
    try:
        out = run_quiet(["powercfg", "/query", "SCHEME_CURRENT", "SUB_SLEEP", RTCWAKE_GUID]).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", out or "")
    return int(match.group(1), 16) != 0 if match else None


def local_ipv4() -> str | None:
    for name, addrs in psutil.net_if_addrs().items():
        stats = psutil.net_if_stats().get(name)
        if not stats or not stats.isup or "vEthernet" in name or "Loopback" in name:
            continue
        for addr in addrs:
            if addr.family == socket.AF_INET and not addr.address.startswith(("127.", "169.254.")):
                return addr.address
    return None


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days} gün {hours} sa"
    if hours:
        return f"{hours} sa {minutes} dk"
    if minutes:
        return f"{minutes} dk"
    return f"{seconds} sn"


def status_text(session_open: bool = True) -> str:
    """session_open=False: oturum açılmadan çalışan kopya. Klavye/fare bilgisi o durumda okunamaz."""
    boot = psutil.boot_time()
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    cpu = psutil.cpu_percent(interval=0.5)
    idle = idle_seconds() if session_open else None

    lines = [
        f"🖥️ <b>{html.escape(socket.gethostname())}</b> açık",
        f"⏱️ Açılış: {datetime.fromtimestamp(boot):%d.%m %H:%M} ({format_duration(time.time() - boot)} önce)",
        f"🧠 CPU %{cpu:.0f} · RAM %{mem.percent:.0f} ({mem.used / 2**30:.1f}/{mem.total / 2**30:.0f} GB)",
        f"💾 C: {disk.free / 2**30:.0f} GB boş",
    ]
    if not session_open:
        lines.append("👤 Oturum açık değil (giriş ekranında)")
    elif idle is not None:
        lines.append(f"🖱️ Son klavye/fare hareketi: {format_duration(idle)} önce")
    ip = local_ipv4()
    if ip:
        lines.append(f"🌐 Yerel IP: {ip}")
    return "\n".join(lines)
