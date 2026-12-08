"""Shared helper functions for the Desman Lock integration."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .const import LOG_TYPE_OPEN_DOOR

AUTO_LOCK_TEXT = "自动上锁"
DOORBELL_RING_TEXT = "按响了门铃"

# The cloud log content is Chinese regardless of the Home Assistant language,
# e.g. "【聪】使用指纹 右手食指开锁". The finger fragment is kept verbatim so
# automations can match the text the user sees in the Desman app.
_FINGER_RE = re.compile(r"(左手|右手)?\s*(拇指|食指|中指|无名指|小指)")
_HAND_MAP = {"左手": "left", "右手": "right"}


def extract_open_user(content: str | None) -> str | None:
    """Extract opener name from DSM log content."""
    if not content or content == AUTO_LOCK_TEXT or DOORBELL_RING_TEXT in content:
        return None
    if content == "密码开锁":
        return content
    if "【" in content and "】" in content:
        return content.split("【", 1)[1].split("】", 1)[0]
    return content


def latest_open_user(records: list[dict] | None) -> str | None:
    """Return the latest opener by scanning open-door records newest-first."""
    return latest_open_user_record(records).get("user")


def extract_open_finger(content: str | None) -> tuple[str | None, str | None]:
    """Return ``(finger text, hand)`` parsed from the cloud log content.

    ``finger text`` is the fragment exactly as the app shows it ("右手食指"),
    ``hand`` is ``"left"``/``"right"`` or ``None`` when the log omits it.
    """
    if not content:
        return None, None
    match = _FINGER_RE.search(str(content))
    if not match:
        return None, None
    hand = _HAND_MAP.get(match.group(1) or "")
    return match.group(0).strip(), hand


def unlock_event_key(record: dict[str, Any]) -> str:
    """Return the de-duplication key for one unlock record.

    The cloud log only has minute precision, so two unlocks by the same person
    with the same method inside one minute collapse into one key. That is the
    same limitation the Desman app has.
    """
    return f"{record.get('datetime') or ''}|{record.get('content') or ''}"


def unlock_event_payload(record: dict[str, Any]) -> dict[str, Any]:
    """Build the bus event payload for a newly observed unlock."""
    content = str(record.get("content") or "")
    finger, hand = extract_open_finger(content)
    return {
        "person": extract_open_user(content),
        "finger": finger,
        "hand": hand,
        "method": record.get("logType"),
        "date": record.get("logDate"),
        "time": record.get("logTime"),
        "datetime": record.get("datetime"),
        "content": content,
    }


def latest_open_time_record(records: list[dict] | None) -> dict[str, Any]:
    """Return the latest open-door record, excluding doorbell rings."""
    for day in records or []:
        day = day or {}
        for detail in day.get("logDetails") or []:
            if str(detail.get("logTypeInt")) != str(LOG_TYPE_OPEN_DOOR):
                continue
            if DOORBELL_RING_TEXT in str(detail.get("content") or ""):
                continue
            return _record_with_datetime(day, detail)
    return {}


def open_user_records(records: list[dict] | None) -> list[dict[str, Any]]:
    """Return every open-door record that names an opener, newest first.

    Doorbell rings and ``自动上锁`` entries never name an opener, so they are not
    unlock events and are filtered out here. The result is sorted by timestamp
    instead of trusting the cloud to return days and details newest-first: the
    unlock dispatcher treats the head of this list as "the latest record", and
    an ordering surprise would either drop a real unlock or replay old ones.
    """
    found: list[dict[str, Any]] = []
    for day in records or []:
        day = day or {}
        for detail in day.get("logDetails") or []:
            if str(detail.get("logTypeInt")) != str(LOG_TYPE_OPEN_DOOR):
                continue
            user = extract_open_user(detail.get("content"))
            if user:
                found.append(_record_with_datetime(day, detail, user))
    # ``datetime`` is a sortable ``YYYY-MM-DD HH:MM`` string; records without a
    # timestamp keep their relative position at the end.
    found.sort(key=lambda item: str(item.get("datetime") or ""), reverse=True)
    return found


def latest_open_user_record(records: list[dict] | None) -> dict[str, Any]:
    """Return the latest opener and the matching open-door record."""
    found = open_user_records(records)
    return found[0] if found else {}


def _record_with_datetime(
    day: dict[str, Any],
    detail: dict[str, Any],
    user: str | None = None,
) -> dict[str, Any]:
    """Return a flattened open-door detail enriched with datetime."""
    result = dict(detail)
    log_date = day.get("logDate")
    log_time = detail.get("logTime")
    if log_date and log_time:
        result["datetime"] = f"{log_date} {log_time}"
    elif log_date:
        result["datetime"] = log_date
    result["dayTag"] = day.get("dayTag")
    result["weekTag"] = day.get("weekTag")
    if user is not None:
        result["user"] = user
    return result


_LOG_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")

# Cloud log timestamps are local wall-clock strings. A gap larger than this
# means the HA timezone does not match the lock's, so time-based inference
# must be disabled rather than silently producing a wrong state.
_MAX_CLOCK_SKEW_SECONDS = 300


def parse_log_datetime(value: Any) -> datetime | None:
    """Parse a cloud ``logDate logTime`` string into a naive local datetime.

    ``fromisoformat`` accepts every format in use and is roughly a hundred
    times faster than ``strptime`` (0.1 us against 10 us), which matters: this
    runs once per log record every time a state is written. ``strptime`` stays
    as the fallback for odd shapes such as a trailing weekday.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in _LOG_TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def cloud_lock_state(
    records: list[dict] | None,
    *,
    local_now: datetime | None = None,
    unlock_hold_seconds: int = 0,
) -> tuple[bool | None, str]:
    """Return (is_locked, source) inferred from the newest open-door record.

    A plain unlock record is an *event*, not a persistent state: Desman locks
    re-lock themselves within seconds. It therefore only counts as unlocked
    for ``unlock_hold_seconds`` after the logged time, after which the lock is
    assumed to have auto-locked. An explicit ``自动上锁`` record is authoritative.
    When the log timestamp cannot be compared to the local clock, the legacy
    behaviour is kept and reported as a distinct source.
    """
    record = latest_open_time_record(records)
    log_type = record.get("logType")
    content = record.get("content")
    if log_type == AUTO_LOCK_TEXT or content == AUTO_LOCK_TEXT:
        return True, "cloud_auto_lock"
    if not (log_type or content):
        return None, "unknown"

    if local_now is None or unlock_hold_seconds <= 0:
        return False, "cloud_record"

    logged_at = parse_log_datetime(record.get("datetime"))
    if logged_at is None:
        return False, "cloud_record_undated"

    elapsed = (local_now - logged_at).total_seconds()
    if elapsed < -_MAX_CLOCK_SKEW_SECONDS:
        return False, "cloud_record_time_mismatch"
    if elapsed < unlock_hold_seconds:
        return False, "cloud_unlock_recent"
    return True, "cloud_unlock_expired"


def resolve_lock_state(
    records: list[dict] | None,
    last_unlock_at: datetime | None,
    unlock_hold_seconds: int,
    now: datetime,
    local_now: datetime | None = None,
) -> tuple[bool | None, str]:
    """Resolve (is_locked, source) from cloud records and a local unlock.

    Pure function so the state inference can be tested without Home Assistant.
    ``now`` is a UTC-aware clock used for the local (button) unlock window;
    ``local_now`` is a naive local wall clock matching the cloud log format.
    ``unlock_hold_seconds <= 0`` disables both optimistic windows.
    """
    cloud, source = cloud_lock_state(
        records,
        local_now=local_now,
        unlock_hold_seconds=unlock_hold_seconds,
    )
    if last_unlock_at is not None and unlock_hold_seconds > 0:
        elapsed = (now - last_unlock_at).total_seconds()
        if elapsed < unlock_hold_seconds:
            return False, "unlock_in_progress"
        # The local window only covers the unlock this integration issued. A
        # cloud record that is still inside its own window is newer evidence
        # (someone else just opened the door), so it must win instead of being
        # overridden with "locked".
        if cloud is False and source != "cloud_unlock_recent":
            return True, "auto_lock_timeout"
    return cloud, source
