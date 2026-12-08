"""Regression tests for the pure helpers.

Everything here runs without a Home Assistant core instance: the lock-state
inference and the unlock-record parsing are pure functions, and they are the
part where a silent mistake shows up as a wrong state on a user's dashboard.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from custom_components.desmanlock import helpers

# Fixed clocks: cloud log timestamps are local wall-clock strings, the local
# unlock window uses an aware UTC clock.
LOCAL_NOW = datetime(2026, 12, 6, 9, 40)  # noqa: DTZ001 - mirrors the cloud format
UTC_NOW = datetime(2026, 12, 6, 1, 40, tzinfo=timezone.utc)


def detail(time: str, content: str, log_type_int: int = 1, log_type: str = "开锁") -> dict:
    """Return one cloud log detail."""
    return {"logTime": time, "content": content, "logTypeInt": log_type_int, "logType": log_type}


def day(date: str, *details: dict) -> dict:
    """Return one cloud log day group."""
    return {"logDate": date, "logDetails": list(details)}


def records_ago(seconds: int) -> list[dict]:
    """Return an open-door record logged ``seconds`` ago (minute precision)."""
    stamp = LOCAL_NOW - timedelta(seconds=seconds)
    return [day(stamp.strftime("%Y-%m-%d"), detail(stamp.strftime("%H:%M"), "【桂平】使用指纹 右手食指开锁"))]


# --- record parsing -------------------------------------------------------


def test_open_user_records_sorts_newest_first_across_days():
    records = [
        day("2026-12-05", detail("08:00", "【爸爸】使用指纹 右手食指开锁")),
        day(
            "2026-12-06",
            detail("09:30", "【妈妈】密码开锁"),
            detail("07:10", "【我】使用指纹 左手拇指开锁"),
        ),
    ]
    found = helpers.open_user_records(records)

    assert [item["datetime"] for item in found] == [
        "2026-12-06 09:30",
        "2026-12-06 07:10",
        "2026-12-05 08:00",
    ]
    assert [item["user"] for item in found] == ["妈妈", "我", "爸爸"]


def test_open_user_records_skips_auto_lock_and_doorbell():
    records = [
        day(
            "2026-12-06",
            detail("09:39", "自动上锁"),
            detail("09:35", "按响了门铃"),
            detail("09:30", "【妈妈】密码开锁"),
        )
    ]
    found = helpers.open_user_records(records)

    assert [item["user"] for item in found] == ["妈妈"]


def test_latest_open_time_record_skips_doorbell_but_keeps_auto_lock():
    records = [
        day(
            "2026-12-06",
            detail("09:39", "自动上锁"),
            detail("09:35", "按响了门铃"),
        )
    ]

    assert helpers.latest_open_time_record(records)["content"] == "自动上锁"
    assert helpers.latest_open_time_record([day("2026-12-06", detail("09:35", "按响了门铃"))]) == {}


def test_extract_open_user_variants():
    assert helpers.extract_open_user("【桂平】使用指纹 右手食指开锁") == "桂平"
    assert helpers.extract_open_user("密码开锁") == "密码开锁"
    assert helpers.extract_open_user("临时密码开锁") == "临时密码开锁"
    assert helpers.extract_open_user("自动上锁") is None
    assert helpers.extract_open_user("按响了门铃") is None
    assert helpers.extract_open_user(None) is None


def test_extract_open_finger():
    assert helpers.extract_open_finger("【桂平】使用指纹 右手食指开锁") == ("右手食指", "right")
    assert helpers.extract_open_finger("使用指纹 左手拇指开锁") == ("左手拇指", "left")
    assert helpers.extract_open_finger("使用指纹 拇指开锁") == ("拇指", None)
    assert helpers.extract_open_finger("密码开锁") == (None, None)
    assert helpers.extract_open_finger(None) == (None, None)


def test_unlock_event_payload():
    record = {
        "datetime": "2026-12-06 09:30",
        "logDate": "2026-12-06",
        "logTime": "09:30",
        "logType": "指纹开锁",
        "logTypeInt": 1,
        "content": "【桂平】使用指纹 右手食指开锁",
    }

    assert helpers.unlock_event_payload(record) == {
        "person": "桂平",
        "finger": "右手食指",
        "hand": "right",
        "method": "指纹开锁",
        "date": "2026-12-06",
        "time": "09:30",
        "datetime": "2026-12-06 09:30",
        "content": "【桂平】使用指纹 右手食指开锁",
    }


def test_unlock_event_key_is_scoped_to_the_minute():
    first = helpers.unlock_event_key({"datetime": "2026-12-06 09:30", "content": "【A】开锁"})
    again = helpers.unlock_event_key({"datetime": "2026-12-06 09:30", "content": "【A】开锁"})
    later = helpers.unlock_event_key({"datetime": "2026-12-06 09:31", "content": "【A】开锁"})

    assert first == again
    assert first != later


def test_parse_log_datetime_accepts_the_formats_in_use():
    assert helpers.parse_log_datetime("2026-12-06 09:30:15") == datetime(2026, 12, 6, 9, 30, 15)  # noqa: DTZ001
    assert helpers.parse_log_datetime("2026-12-06 09:30") == datetime(2026, 12, 6, 9, 30)  # noqa: DTZ001
    assert helpers.parse_log_datetime("2026-12-06") == datetime(2026, 12, 6)  # noqa: DTZ001
    assert helpers.parse_log_datetime(" 2026-12-06 09:30 ") == datetime(2026, 12, 6, 9, 30)  # noqa: DTZ001
    assert helpers.parse_log_datetime("") is None
    assert helpers.parse_log_datetime(None) is None
    assert helpers.parse_log_datetime(20261206) is None


# --- lock-state inference -------------------------------------------------


def test_cloud_state_unknown_without_records():
    assert helpers.cloud_lock_state([], local_now=LOCAL_NOW, unlock_hold_seconds=30) == (None, "unknown")
    assert helpers.cloud_lock_state(None, local_now=LOCAL_NOW, unlock_hold_seconds=30) == (None, "unknown")


def test_cloud_state_auto_lock_record_is_authoritative():
    records = [day("2026-12-06", detail("09:39", "自动上锁"))]

    assert helpers.cloud_lock_state(records, local_now=LOCAL_NOW, unlock_hold_seconds=30) == (
        True,
        "cloud_auto_lock",
    )


def test_cloud_state_unlock_window_expires():
    # Cloud timestamps only carry minutes, so "just now" is the current minute.
    assert helpers.cloud_lock_state(records_ago(0), local_now=LOCAL_NOW, unlock_hold_seconds=30) == (
        False,
        "cloud_unlock_recent",
    )
    assert helpers.cloud_lock_state(records_ago(600), local_now=LOCAL_NOW, unlock_hold_seconds=30) == (
        True,
        "cloud_unlock_expired",
    )


def test_cloud_state_hold_zero_keeps_the_legacy_reading():
    assert helpers.cloud_lock_state(records_ago(10), local_now=LOCAL_NOW, unlock_hold_seconds=0) == (
        False,
        "cloud_record",
    )
    # No local clock at all is the same fallback.
    assert helpers.cloud_lock_state(records_ago(10), local_now=None, unlock_hold_seconds=30) == (
        False,
        "cloud_record",
    )


def test_cloud_state_time_mismatch_falls_back_instead_of_guessing():
    future = records_ago(-3600)

    assert helpers.cloud_lock_state(future, local_now=LOCAL_NOW, unlock_hold_seconds=30) == (
        False,
        "cloud_record_time_mismatch",
    )


def test_cloud_state_undated_record():
    records = [{"logDetails": [detail("09:30", "【桂平】密码开锁")]}]

    assert helpers.cloud_lock_state(records, local_now=LOCAL_NOW, unlock_hold_seconds=30) == (
        False,
        "cloud_record_undated",
    )


def test_local_unlock_window_overrides_an_older_cloud_record():
    state = helpers.resolve_lock_state(
        records_ago(600),
        UTC_NOW - timedelta(seconds=10),
        30,
        UTC_NOW,
        local_now=LOCAL_NOW,
    )

    assert state == (False, "unlock_in_progress")


def test_local_window_expiry_reports_a_timeout_for_undated_cloud_records():
    records = [{"logDetails": [detail("09:30", "【桂平】密码开锁")]}]
    state = helpers.resolve_lock_state(
        records,
        UTC_NOW - timedelta(seconds=90),
        30,
        UTC_NOW,
        local_now=LOCAL_NOW,
    )

    assert state == (True, "auto_lock_timeout")


def test_expired_local_window_keeps_an_expired_cloud_verdict():
    state = helpers.resolve_lock_state(
        records_ago(600),
        UTC_NOW - timedelta(seconds=90),
        30,
        UTC_NOW,
        local_now=LOCAL_NOW,
    )

    assert state == (True, "cloud_unlock_expired")


def test_recent_cloud_unlock_beats_an_expired_local_window():
    state = helpers.resolve_lock_state(
        records_ago(0),
        UTC_NOW - timedelta(seconds=90),
        30,
        UTC_NOW,
        local_now=LOCAL_NOW,
    )

    assert state == (False, "cloud_unlock_recent")


def test_hold_zero_disables_the_local_window():
    state = helpers.resolve_lock_state(
        records_ago(10),
        UTC_NOW - timedelta(seconds=1),
        0,
        UTC_NOW,
        local_now=LOCAL_NOW,
    )

    assert state == (False, "cloud_record")


def test_parse_log_datetime_agrees_with_strptime_on_every_format():
    # The fast path (fromisoformat) has to accept exactly what the old
    # strptime list accepted, including odd shapes that fall through to it.
    from datetime import datetime

    for text, fmt in (
        ("2026-12-06 09:30:15", "%Y-%m-%d %H:%M:%S"),
        ("2026-12-06 09:30", "%Y-%m-%d %H:%M"),
        ("2026-12-06", "%Y-%m-%d"),
        ("2026-12-06 09:30:15 ", "%Y-%m-%d %H:%M:%S"),
        (" 2026-12-06", "%Y-%m-%d"),
    ):
        assert helpers.parse_log_datetime(text) == datetime.strptime(text.strip(), fmt)  # noqa: DTZ007
    for junk in ("", "   ", "2026/12/06", "昨天", "2026-13-45"):
        assert helpers.parse_log_datetime(junk) is None
