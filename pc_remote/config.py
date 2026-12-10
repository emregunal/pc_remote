"""`.env` dosyasından ayarları okur ve eşleştirilen kullanıcıyı geri yazar."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
LOG_DIR = ROOT / "logs"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    bot_token: str
    allowed_user_ids: frozenset[int]
    # Kapat / yeniden başlat komutundan sonra Windows'un bekleyeceği süre (iptal şansı).
    shutdown_delay_s: int = 30
    # Bundan eski mesajlardaki güç komutları uygulanmaz (ör. PC kapalıyken birikmiş olanlar).
    max_command_age_s: int = 120
    # Nöbet modu: PC uyurken bu aralıkla kısa süre uyanıp "uyandır" isteği var mı bakar. 0 = kapalı.
    patrol_interval_s: int = 3600
    # Nöbet sessiz saatleri (yerel saat, başlangıç-bitiş): bu aralıkta kontrol için uyanılmaz,
    # sıradaki kontrol bitiş saatine kaydırılır. None = sessiz saat yok.
    patrol_quiet_hours: tuple[int, int] | None = (21, 9)
    # Bu kadar süre kimse kullanmazsa (klavye/fare yok, açık tutan program yok) PC kendiliğinden
    # uyur. 0 = kapalı.
    idle_sleep_s: int = 3600


# Otomatik uyku bundan kısa olamaz: uyumadan 5 dk önce Telegram'dan haber verilir.
MIN_IDLE_SLEEP_MIN = 10


def format_quiet_hours(quiet: tuple[int, int]) -> str:
    return f"{quiet[0]:02d}:00–{quiet[1]:02d}:00"


def parse_quiet_hours(raw: str) -> tuple[int, int] | None:
    """"21-9" -> (21, 9). "yok" -> None."""
    raw = raw.strip().lower()
    if raw in ("yok", "kapali", "kapalı", "0"):
        return None
    start, sep, end = raw.partition("-")
    try:
        quiet = (int(start), int(end))
    except ValueError:
        quiet = None
    if not sep or quiet is None or not all(0 <= h <= 23 for h in quiet) or quiet[0] == quiet[1]:
        raise ConfigError(f"NOBET_SESSIZ_SAATLER '21-9' gibi olmalı (ya da 'yok'), gelen: {raw!r}")
    return quiet


def parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def parse_user_ids(raw: str) -> frozenset[int]:
    ids = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.lstrip("-").isdigit():
            raise ConfigError(f"ALLOWED_USER_IDS içinde geçersiz değer: {part!r}")
        ids.add(int(part))
    return frozenset(ids)


def _int(values: dict[str, str], key: str, default: int, minimum: int) -> int:
    raw = values.get(key, "").strip()
    if not raw:
        return default
    try:
        number = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} bir sayı olmalı, gelen: {raw!r}") from exc
    if number < minimum:
        raise ConfigError(f"{key} en az {minimum} olmalı, gelen: {number}")
    return number


def load_config(path: Path = ENV_PATH) -> Config:
    if not path.exists():
        raise ConfigError(
            f"{path.name} bulunamadı. .env.example dosyasını .env olarak kopyalayıp BOT_TOKEN yaz."
        )
    values = parse_env(path.read_text(encoding="utf-8"))
    token = values.get("BOT_TOKEN", "").strip()
    if not token or ":" not in token:
        raise ConfigError("BOT_TOKEN boş ya da hatalı. @BotFather'dan aldığın token'ı .env'e yaz.")
    patrol_min = _int(values, "NOBET_ARALIK_DK", 60, minimum=0)
    quiet_raw = values.get("NOBET_SESSIZ_SAATLER", "").strip()
    quiet = parse_quiet_hours(quiet_raw) if quiet_raw else Config.patrol_quiet_hours
    idle_min = _int(values, "OTOMATIK_UYKU_DK", Config.idle_sleep_s // 60, minimum=0)
    if 0 < idle_min < MIN_IDLE_SLEEP_MIN:
        raise ConfigError(f"OTOMATIK_UYKU_DK 0 (kapalı) ya da en az {MIN_IDLE_SLEEP_MIN} olmalı, gelen: {idle_min}")
    return Config(
        bot_token=token,
        allowed_user_ids=parse_user_ids(values.get("ALLOWED_USER_IDS", "")),
        shutdown_delay_s=_int(values, "SHUTDOWN_DELAY", 30, minimum=0),
        max_command_age_s=_int(values, "MAX_COMMAND_AGE", 120, minimum=10),
        patrol_interval_s=patrol_min * 60,
        patrol_quiet_hours=quiet,
        idle_sleep_s=idle_min * 60,
    )


def add_allowed_user(user_id: int, path: Path = ENV_PATH) -> None:
    """Kullanıcıyı .env'deki ALLOWED_USER_IDS satırına ekler; diğer satırlara dokunmaz."""
    lines = path.read_text(encoding="utf-8").splitlines()
    for i, raw in enumerate(lines):
        if raw.strip().startswith("ALLOWED_USER_IDS") and "=" in raw:
            current = parse_user_ids(raw.partition("=")[2])
            merged = sorted(current | {user_id})
            lines[i] = "ALLOWED_USER_IDS=" + ",".join(str(x) for x in merged)
            break
    else:
        lines.append(f"ALLOWED_USER_IDS={user_id}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
