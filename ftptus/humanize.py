"""Human-readable sizes, rates and durations."""
from __future__ import annotations

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def human_size(num: float | None) -> str:
    if num is None:
        return "-"
    n = float(num)
    for unit in _UNITS:
        if abs(n) < 1024.0 or unit == _UNITS[-1]:
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} PiB"


def human_rate(bytes_per_sec: float | None) -> str:
    if bytes_per_sec is None or bytes_per_sec <= 0:
        return "-"
    return f"{human_size(bytes_per_sec)}/s"


def human_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds != seconds or seconds == float("inf"):
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours:02d}h"


# ---- plain-language versions for the main window --------------------------
# Decimal units (1 GB = 1,000,000,000 bytes), as drives are labelled and as
# most people expect.  The binary versions above stay for logs and details.
_DECIMAL = ("B", "kB", "MB", "GB", "TB", "PB")


def friendly_size(num: float | None) -> str:
    if num is None:
        return ""
    n = float(num)
    for unit in _DECIMAL:
        if abs(n) < 1000 or unit == _DECIMAL[-1]:
            if unit == "B":
                return f"{int(n)} bytes" if n != 1 else "1 byte"
            if abs(n) >= 100:
                return f"{n:.0f} {unit}"
            return f"{n:.1f} {unit}"
        n /= 1000.0
    return f"{n:.1f} PB"


def friendly_speed(bytes_per_sec: float | None) -> str:
    if not bytes_per_sec or bytes_per_sec <= 0:
        return ""
    return f"{friendly_size(bytes_per_sec)}/s"


def friendly_eta(seconds: float | None) -> str:
    """'about 9 min left' - rounded the way a person would say it."""
    if seconds is None or seconds != seconds or seconds < 0 or seconds == float("inf"):
        return ""
    s = int(seconds)
    if s < 45:
        return "less than a minute left"
    minutes = round(s / 60)
    if minutes < 60:
        return f"about {minutes} min left"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"about {hours} h {minutes} min left" if minutes else f"about {hours} h left"
    days, hours = divmod(hours, 24)
    return f"about {days} day{'s' if days != 1 else ''} {hours} h left"


def friendly_date(ts: float | None, now: float | None = None) -> str:
    """'Today, 14:32' / 'Yesterday, 09:10' / 'Tuesday' / '12 Mar' / '12 Mar 2024'."""
    import datetime as _dt
    if not ts:
        return ""
    try:
        when = _dt.datetime.fromtimestamp(ts)
    except (OverflowError, OSError, ValueError):
        return ""
    today = _dt.datetime.fromtimestamp(now).date() if now else _dt.date.today()
    days = (today - when.date()).days
    if days == 0:
        return f"Today, {when:%H:%M}"
    if days == 1:
        return f"Yesterday, {when:%H:%M}"
    if 1 < days < 7:
        return f"{when:%A}"
    if when.year == today.year:
        return f"{when.day} {when:%b}"
    return f"{when.day} {when:%b %Y}"
