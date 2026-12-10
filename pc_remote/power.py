"""Windows güç işlemleri: uyku, hazırda bekletme, kilitleme, kapatma, yeniden başlatma.

Not: Uyku için `rundll32 powrprof.dll,SetSuspendState` KULLANILMIYOR. Hazırda bekletme
açık olan sistemlerde rundll32 parametreleri yanlış geçirdiği için PC uyku yerine
hazırda bekletmeye geçer. Burada SetSuspendState doğrudan ve doğru parametrelerle çağrılır.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes

CREATE_NO_WINDOW = 0x08000000
ERROR_SHUTDOWN_NOT_IN_PROGRESS = 1116


class PowerError(Exception):
    pass


# --- SeShutdownPrivilege -----------------------------------------------------------------

class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", _LUID_AND_ATTRIBUTES * 1)]


def _enable_shutdown_privilege() -> None:
    """SetSuspendState, çağıran işlemde SeShutdownPrivilege'in etkin olmasını ister."""
    TOKEN_ADJUST_PRIVILEGES = 0x0020
    TOKEN_QUERY = 0x0008
    SE_PRIVILEGE_ENABLED = 0x00000002

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_LUID)]
    advapi32.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES),
        wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
    ]

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(token)
    ):
        raise PowerError(f"OpenProcessToken başarısız (hata {ctypes.get_last_error()})")
    try:
        luid = _LUID()
        if not advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid)):
            raise PowerError(f"LookupPrivilegeValue başarısız (hata {ctypes.get_last_error()})")
        tp = _TOKEN_PRIVILEGES(1, (_LUID_AND_ATTRIBUTES * 1)(_LUID_AND_ATTRIBUTES(luid, SE_PRIVILEGE_ENABLED)))
        advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
        err = ctypes.get_last_error()
        if err != 0:  # ERROR_NOT_ALL_ASSIGNED (1300) dahil
            raise PowerError(f"Kapatma yetkisi alınamadı (hata {err})")
    finally:
        kernel32.CloseHandle(token)


def _suspend(hibernate: bool) -> None:
    _enable_shutdown_privilege()
    powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
    powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
    powrprof.SetSuspendState.restype = ctypes.c_ubyte
    # (hibernate, force [Vista+ yok sayılır], wakeupEventsDisabled=False -> WoL/zamanlayıcılar çalışsın)
    if not powrprof.SetSuspendState(1 if hibernate else 0, 0, 0):
        raise PowerError(f"SetSuspendState başarısız (hata {ctypes.get_last_error()})")


# --- Herkese açık işlemler ---------------------------------------------------------------

def sleep() -> None:
    """Normal uyku (S3). Çağrı, bilgisayar uyanınca geri döner."""
    _suspend(hibernate=False)


def hibernate() -> None:
    _suspend(hibernate=True)


def lock() -> None:
    if not ctypes.WinDLL("user32", use_last_error=True).LockWorkStation():
        raise PowerError(f"LockWorkStation başarısız (hata {ctypes.get_last_error()})")


def run_quiet(args: list[str], timeout_s: float = 15) -> subprocess.CompletedProcess:
    """Konsol penceresi açmadan komut çalıştırır.

    powercfg/shutdown çıktısı konsolun OEM kod sayfasındadır (Türkçe Windows'ta cp857);
    varsayılan ANSI (cp1254) ile okunursa Türkçe karakterlerde çöker.
    """
    return subprocess.run(
        args,
        capture_output=True,
        encoding="oem" if sys.platform == "win32" else "utf-8",
        errors="replace",
        timeout=timeout_s,
        creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def _shutdown_exe(*args: str) -> subprocess.CompletedProcess:
    return run_quiet(["shutdown.exe", *args])


def shutdown(delay_s: int) -> None:
    # /sg: "Otomatik yeniden başlatma oturum açma" açıksa, bir sonraki açılışta (ör. WoL ile)
    # Windows kullanıcıyı kilitli şekilde oturum açtırır, böylece bot da kendiliğinden başlar.
    result = _shutdown_exe("/sg", "/t", str(delay_s), "/c", "Uzaktan kapatma (Telegram). İptal: /iptal")
    if result.returncode != 0:
        raise PowerError(f"shutdown /sg başarısız ({result.returncode}): {result.stderr.strip()}")


def restart(delay_s: int) -> None:
    result = _shutdown_exe("/g", "/t", str(delay_s), "/c", "Uzaktan yeniden başlatma (Telegram). İptal: /iptal")
    if result.returncode != 0:
        raise PowerError(f"shutdown /g başarısız ({result.returncode}): {result.stderr.strip()}")


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_AWAYMODE_REQUIRED = 0x00000040
_SYSTEM_EXECUTION_STATE = 16  # CallNtPowerInformation bilgi türü


def keep_awake(on: bool) -> None:
    """Çağıran iş parçacığı adına sistemin uyumasını engeller (on=True) ya da serbest bırakır.

    Windows bu isteği iş parçacığı başına tutar: açan iş parçacığı kapatmalıdır.
    Uyandırma zamanlayıcısıyla uyanınca Windows ~2 dk sonra kendiliğinden tekrar uyur;
    bu istek o "gözetimsiz uyanma" süresini de iptal eder.
    """
    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
    ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))


def awake_requests(release_own: bool = False) -> int:
    """Şu an bilgisayarı açık tutmak isteyen programların ES_* bayrakları (hepsi birlikte).

    Film ya da sunum ekranı açık tutar (ES_DISPLAY_REQUIRED); indirme, yedekleme ya da güncelleme
    sistemi açık tutar (ES_SYSTEM_REQUIRED). Yönetici yetkisi gerekmez.

    release_own=True: çağıran iş parçacığının kendi keep_awake(True) isteği sonuca karışmasın diye
    okuma süresince bırakılır. Bırakmadan önce Windows'un boşta sayacı sıfırlanır; böylece
    "gözetimsiz uyanma" süresi o kısa anda dolmuş sayılıp sistem uyumaz.
    """
    k32 = ctypes.windll.kernel32
    if release_own:
        k32.SetThreadExecutionState(ctypes.c_uint(ES_SYSTEM_REQUIRED))  # yalnızca sayacı sıfırlar
        k32.SetThreadExecutionState(ctypes.c_uint(ES_CONTINUOUS))
    try:
        powrprof = ctypes.WinDLL("powrprof")
        powrprof.CallNtPowerInformation.argtypes = [
            ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ]
        powrprof.CallNtPowerInformation.restype = wintypes.LONG
        state = wintypes.ULONG(0)
        status = powrprof.CallNtPowerInformation(
            _SYSTEM_EXECUTION_STATE, None, 0, ctypes.byref(state), ctypes.sizeof(state)
        )
        return state.value if status == 0 else 0
    finally:
        if release_own:
            k32.SetThreadExecutionState(ctypes.c_uint(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))


class WakeTimer:
    """Sistemi uykudan belirli bir anda uyandıran Windows bekleme zamanlayıcısı.

    Mutlak (UTC) zaman kullanılır: göreli zamanlayıcılar uykuda geçen süreyi saymayabilir.
    Zamanlayıcı bu işlem açık kaldıkça geçerlidir; işlem kapanınca iptal olur.
    """

    _UNIX_TO_FILETIME_S = 11_644_473_600
    _ERROR_NOT_SUPPORTED = 50

    def __init__(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateWaitableTimerW.restype = wintypes.HANDLE
        k32.CreateWaitableTimerW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.SetWaitableTimer.restype = wintypes.BOOL
        k32.SetWaitableTimer.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(ctypes.c_longlong), wintypes.LONG,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
        ]
        k32.CancelWaitableTimer.argtypes = [wintypes.HANDLE]
        self._k32 = k32
        self._handle = k32.CreateWaitableTimerW(None, True, None)
        if not self._handle:
            raise PowerError(f"CreateWaitableTimer başarısız (hata {ctypes.get_last_error()})")
        self.due_at: float | None = None

    def arm_at(self, unix_time: float) -> None:
        due = ctypes.c_longlong(int((unix_time + self._UNIX_TO_FILETIME_S) * 10_000_000))
        ctypes.set_last_error(0)
        # fResume=True: sistem uyuyorsa bu anda uyandır.
        if not self._k32.SetWaitableTimer(self._handle, ctypes.byref(due), 0, None, None, True):
            raise PowerError(f"SetWaitableTimer başarısız (hata {ctypes.get_last_error()})")
        if ctypes.get_last_error() == self._ERROR_NOT_SUPPORTED:
            raise PowerError("Bu sistem zamanlayıcıyla uykudan uyanmayı desteklemiyor.")
        self.due_at = unix_time

    def cancel(self) -> None:
        self._k32.CancelWaitableTimer(self._handle)
        self.due_at = None


def cancel_shutdown() -> bool:
    """Bekleyen kapatma/yeniden başlatmayı iptal eder. Bekleyen yoksa False döner."""
    result = _shutdown_exe("/a")
    if result.returncode == 0:
        return True
    if result.returncode == ERROR_SHUTDOWN_NOT_IN_PROGRESS:
        return False
    raise PowerError(f"shutdown /a başarısız ({result.returncode}): {result.stderr.strip()}")
