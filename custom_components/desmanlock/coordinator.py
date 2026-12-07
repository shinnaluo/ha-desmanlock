"""Coordinator for the Desman Lock integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import DesmanLockApiClient, DesmanLockApiError
from .bluetooth import DesmanBluetoothLock
from .const import (
    BATTERY_CURVE_POLL_INTERVAL,
    DEFAULT_UNLOCK_HOLD_SECONDS,
    DOMAIN,
    EVENT_UNLOCK,
    LOG_TYPE_ACTION,
    LOG_TYPE_ALARM,
    LOG_TYPE_OPEN_DOOR,
    MAX_UNLOCK_EVENTS_PER_POLL,
    MAX_UNLOCK_HOLD_SECONDS,
    RECORD_PAGE_SIZE,
    RECORD_PAGE_SIZE_FALLBACK,
    UNLOCK_KEY_HISTORY,
)
from .exceptions import DesmanLockAuthError
from .helpers import (
    AUTO_LOCK_TEXT,
    latest_open_time_record,
    open_user_records,
    parse_log_datetime,
    resolve_lock_state,
    unlock_event_key,
    unlock_event_payload,
)

_LOGGER = logging.getLogger(__name__)


class DesmanLockDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Desman Lock data update coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: DesmanLockApiClient,
        lock_id: str,
        scan_interval: int,
        unlock_hold_seconds: int = DEFAULT_UNLOCK_HOLD_SECONDS,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
            # The cloud payload is identical between polls most of the time and
            # the merge below produces an equal dict, so there is nothing for
            # the entities to re-render. Leaving this at the default re-wrote
            # every entity (and a recorder row for each) every scan interval
            # even when the lock had not been touched.
            always_update=False,
        )
        self.api = api
        self.lock_id = lock_id
        self.bluetooth = DesmanBluetoothLock(hass, api, {}, {}, {})
        # Storage written by an older version (or edited by hand) can hold any
        # value here; clamp it to the range the options form allows, otherwise a
        # stray 100000 would report the door as unlocked for a day.
        self.unlock_hold_seconds = min(MAX_UNLOCK_HOLD_SECONDS, max(0, int(unlock_hold_seconds)))
        self.last_unlock_at: datetime | None = None
        self._unlock_hold_cancel: Callable[[], None] | None = None
        self._log_hold_cancel: Callable[[], None] | None = None
        # Unlock records already reported as events, newest last. The first
        # poll only fills this list, so restarting Home Assistant does not
        # replay yesterday's unlock. Bounded by UNLOCK_KEY_HISTORY to survive
        # page shifts.
        self._seen_unlock_keys: list[str] = []
        self._unlock_primed = False
        self._last_unlock_time: datetime | None = None
        self._record_page_size = RECORD_PAGE_SIZE
        self._record_failures = 0
        # Polls since the battery curve was last fetched. Starts at the
        # interval so the very first poll always fetches it.
        self._polls_since_battery_curve = BATTERY_CURVE_POLL_INTERVAL

    @property
    def lock_state(self) -> tuple[bool | None, str]:
        """Return (is_locked, source) for the lock state binary sensor.

        The cloud has no real-time bolt state, so the newest open-door /
        auto-lock log entry is the only authoritative source. A successful
        Bluetooth unlock is reflected immediately for ``unlock_hold_seconds``;
        afterwards the lock is assumed to have auto-locked unless the cloud
        already reports otherwise.
        """
        return resolve_lock_state(
            self.data.get("records") if self.data else None,
            self.last_unlock_at,
            self.unlock_hold_seconds,
            dt_util.utcnow(),
            local_now=dt_util.now().replace(tzinfo=None),
        )

    def mark_unlocked(self) -> None:
        """Record a successful unlock and refresh state listeners immediately."""
        self.last_unlock_at = dt_util.utcnow()
        self.async_update_listeners()
        self._schedule_hold_expiry()

    @callback
    def _schedule_hold_expiry(self) -> None:
        """Re-evaluate the optimistic state when the hold window expires."""
        self.cancel_unlock_hold()
        if self.unlock_hold_seconds <= 0 or self.last_unlock_at is None:
            return
        self._unlock_hold_cancel = async_call_later(self.hass, self.unlock_hold_seconds, self._handle_hold_expired)

    @callback
    def _handle_hold_expired(self, _now: datetime) -> None:
        """Refresh listeners after the optimistic unlock window."""
        self._unlock_hold_cancel = None
        self.async_update_listeners()

    @callback
    def cancel_unlock_hold(self) -> None:
        """Cancel a pending optimistic-state timer."""
        if self._unlock_hold_cancel is not None:
            self._unlock_hold_cancel()
            self._unlock_hold_cancel = None

    def _schedule_log_hold_expiry(self, records: list[dict] | None) -> None:
        """Refresh listeners when a cloud unlock event leaves its hold window.

        The coordinator only polls the cloud every few minutes, so without this
        timer the entity would keep showing "unlocked" long after the lock has
        auto-locked itself.
        """
        self.cancel_log_hold()
        if self.unlock_hold_seconds <= 0:
            return
        record = latest_open_time_record(records)
        if not record:
            return
        if record.get("logType") == AUTO_LOCK_TEXT or record.get("content") == AUTO_LOCK_TEXT:
            return
        logged_at = parse_log_datetime(record.get("datetime"))
        if logged_at is None:
            return
        elapsed = (dt_util.now().replace(tzinfo=None) - logged_at).total_seconds()
        # A log timestamp far in the future means the HA timezone does not
        # match the lock's; time-based inference is disabled in that case.
        if elapsed < -300:
            return
        remaining = self.unlock_hold_seconds - elapsed
        if remaining <= 0:
            return
        self._log_hold_cancel = async_call_later(self.hass, remaining, self._handle_log_hold_expired)

    @callback
    def _handle_log_hold_expired(self, _now: datetime) -> None:
        """Refresh listeners after a cloud unlock event has expired."""
        self._log_hold_cancel = None
        self.async_update_listeners()

    @callback
    def cancel_log_hold(self) -> None:
        """Cancel a pending cloud-log hold timer."""
        if self._log_hold_cancel is not None:
            self._log_hold_cancel()
            self._log_hold_cancel = None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch latest data from DSM cloud."""
        try:
            previous_data = self.data or {}
            lock_id = self.lock_id
            # The lock list and the lock detail are independent of each other,
            # and either one failing makes the whole poll unusable, so they run
            # together. The secondary batch below is the second stage; a poll
            # used to cost three serial round trips and now costs two.
            locks_result, detail_result = await asyncio.gather(
                self.api.async_lock_list(),
                self.api.async_lock_detail(lock_id),
                return_exceptions=True,
            )
            for result in (locks_result, detail_result):
                if isinstance(result, DesmanLockAuthError):
                    raise result
                if isinstance(result, BaseException):
                    raise UpdateFailed(str(result)) from result
            locks = locks_result
            if not locks:
                # An empty list is a real answer, not a failure: a failing
                # request raises above and never reaches this line. Falling
                # back to the previous list (the old behaviour) meant that
                # unbinding the only lock left every entity showing the last
                # values it saw, forever, with nothing in the log.
                raise UpdateFailed(f"Desman account no longer reports lock {self.lock_id}")
            selected_lock = _merge_current_with_previous(
                self._select_lock(locks),
                previous_data.get("lock") or {},
            )
            (
                detail_config,
                battery_curve,
                open_records,
                alarm_records,
                action_records,
            ) = await self._async_fetch_secondary(lock_id, previous_data)
            detail = _merge_current_with_previous(
                detail_result,
                previous_data.get("detail") or {},
            )
            detail_config = _merge_current_with_previous(
                detail_config,
                previous_data.get("detail_config") or {},
            )
            battery_curve = _merge_current_with_previous(
                battery_curve,
                previous_data.get("battery_curve") or {},
            )
            last_open = _last_open_record(open_records) or previous_data.get("last_open") or {}
            last_alarm = _last_alarm_record(alarm_records) or previous_data.get("last_alarm") or {}
            last_action = _last_action_record(action_records) or previous_data.get("last_action") or {}
            last_alarm_snapshot = (
                _last_record_with_picture(alarm_records, LOG_TYPE_ALARM)
                or previous_data.get("last_alarm_snapshot")
                or {}
            )
            self.bluetooth.update_data(selected_lock, detail, detail_config)
            result = {
                "locks": locks,
                "lock": selected_lock,
                "lock_id": lock_id,
                "detail": detail,
                "detail_config": detail_config,
                "battery_curve": battery_curve,
                "records": open_records,
                "alarm_records": alarm_records,
                "action_records": action_records,
                "last_open": last_open,
                "last_alarm": last_alarm,
                "last_action": last_action,
                "last_alarm_snapshot": last_alarm_snapshot,
            }
            self._schedule_log_hold_expiry(open_records)
            self._async_dispatch_unlock(open_records, selected_lock.get("lockName"))
            return result
        except DesmanLockAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DesmanLockApiError as err:
            raise UpdateFailed(str(err)) from err

    async def _async_fetch_secondary(
        self, lock_id: str, previous_data: dict[str, Any]
    ) -> tuple[
        dict[str, Any],
        dict[str, Any],
        list[dict[str, Any]],
        list[dict[str, Any]],
        list[dict[str, Any]],
    ]:
        """Fetch the secondary endpoints concurrently, tolerating failures.

        A failing optional endpoint keeps the previously known value instead
        of failing the whole poll, but an expired session still has to abort
        so Home Assistant can start the re-authentication flow.
        """
        page_size = self._record_page_size
        # The battery curve only moves on the order of hours, so it is fetched
        # every BATTERY_CURVE_POLL_INTERVAL polls and the previous answer is
        # reused in between. Idle polls then cost six requests instead of seven.
        battery_due = self._polls_since_battery_curve >= BATTERY_CURVE_POLL_INTERVAL or not (
            previous_data.get("battery_curve") or {}
        )
        if battery_due:
            battery_call = self.api.async_lock_battery_curve(lock_id)
        else:
            battery_call = asyncio.sleep(0, result=previous_data.get("battery_curve") or {})
        results = await asyncio.gather(
            self.api.async_lock_detail_and_config(lock_id),
            battery_call,
            self.api.async_open_door_records(lock_id, record_type=LOG_TYPE_OPEN_DOOR, page_size=page_size),
            self.api.async_open_door_records(lock_id, record_type=LOG_TYPE_ALARM, page_size=page_size),
            self.api.async_open_door_records(lock_id, record_type=LOG_TYPE_ACTION, page_size=page_size),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, DesmanLockAuthError):
                raise result

        if battery_due:
            self._polls_since_battery_curve = 0
        else:
            self._polls_since_battery_curve += 1

        self._track_record_failures(results[2:])

        def pick(index: int, previous_key: str, empty: Any) -> Any:
            """Return the fresh value, the previous one, or an empty default."""
            result = results[index]
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if not isinstance(result, DesmanLockApiError):
                    raise UpdateFailed(str(result)) from result
                _LOGGER.debug("Failed to fetch %s: %s", previous_key, result)
                return previous_data.get(previous_key) or empty
            return result or empty

        return (
            pick(0, "detail_config", {}),
            pick(1, "battery_curve", {}),
            pick(2, "records", []),
            pick(3, "alarm_records", []),
            pick(4, "action_records", []),
        )

    def _track_record_failures(self, results: list[Any]) -> None:
        """Fall back to the legacy page size when the larger page keeps failing.

        The app asks the log endpoint for 20 records per page; older firmware
        may reject that parameter. Only a poll where *all three* log calls fail
        counts as evidence: the page size is shared by them, so a firmware that
        refuses it refuses it three times. One flaky endpoint (or a single bad
        gateway response) must not shrink the window used for unlock events,
        because the fall back is one-way. Two such polls in a row are treated as
        "this lock does not accept the bigger page".
        """
        failed = bool(results) and all(isinstance(result, DesmanLockApiError) for result in results)
        if not failed:
            self._record_failures = 0
            return
        self._record_failures += 1
        if self._record_failures < 2 or self._record_page_size <= RECORD_PAGE_SIZE_FALLBACK:
            return
        _LOGGER.warning(
            "Lock %s rejected the %d-record log page twice, falling back to %d",
            self.lock_id,
            self._record_page_size,
            RECORD_PAGE_SIZE_FALLBACK,
        )
        self._record_page_size = RECORD_PAGE_SIZE_FALLBACK
        self._record_failures = 0

    @callback
    def _async_dispatch_unlock(self, records: list[dict[str, Any]] | None, lock_name: str | None) -> None:
        """Fire the unlock event for every unlock record not reported yet.

        The page is newest-first, so all new records are published oldest-first
        to keep the automation order chronological. The first poll after a
        restart only records the current page as already seen: replaying a day
        of history as fresh events would switch every light in the house on.
        """
        page = open_user_records(records)
        if not page:
            return
        keys = [unlock_event_key(record) for record in page]
        if not self._unlock_primed:
            self._unlock_primed = True
            self._remember_unlock_keys(page)
            return

        fresh: list[dict[str, Any]] = []
        for record, key in zip(page, keys, strict=True):
            if key in self._seen_unlock_keys:
                continue
            logged_at = parse_log_datetime(record.get("datetime"))
            # A record older than the newest one already reported is a page
            # shift, not a new unlock.
            if self._last_unlock_time is not None and logged_at is not None and logged_at < self._last_unlock_time:
                continue
            fresh.append(record)

        if len(fresh) > MAX_UNLOCK_EVENTS_PER_POLL:
            _LOGGER.debug(
                "Lock %s reported %d unseen unlocks at once, publishing the newest %d",
                self.lock_id,
                len(fresh),
                MAX_UNLOCK_EVENTS_PER_POLL,
            )
            fresh = fresh[:MAX_UNLOCK_EVENTS_PER_POLL]

        for record in reversed(fresh):
            payload = unlock_event_payload(record)
            payload["lock_id"] = self.lock_id
            payload["lock_name"] = lock_name
            self.hass.bus.async_fire(EVENT_UNLOCK, payload)

        self._remember_unlock_keys(page)

    @callback
    def _remember_unlock_keys(self, page: list[dict[str, Any]]) -> None:
        """Track reported records and advance the newest known timestamp."""
        for record in reversed(page):
            key = unlock_event_key(record)
            if key not in self._seen_unlock_keys:
                self._seen_unlock_keys.append(key)
        overflow = len(self._seen_unlock_keys) - UNLOCK_KEY_HISTORY
        if overflow > 0:
            del self._seen_unlock_keys[:overflow]
        for record in page:
            logged_at = parse_log_datetime(record.get("datetime"))
            if logged_at is not None and (self._last_unlock_time is None or logged_at > self._last_unlock_time):
                self._last_unlock_time = logged_at

    def diagnostics_summary(self) -> dict[str, Any]:
        """Return the poll state shown in the diagnostics download.

        Only counters and timestamps: the payload itself is dumped next to this
        block by ``diagnostics.py``, which redacts it first.
        """
        data = self.data or {}
        return {
            "lock_id": self.lock_id,
            "scan_interval_seconds": (
                int(self.update_interval.total_seconds()) if self.update_interval is not None else None
            ),
            "unlock_hold_seconds": self.unlock_hold_seconds,
            "record_page_size": self._record_page_size,
            "record_request_failures": self._record_failures,
            "unlock_poll_primed": self._unlock_primed,
            "seen_unlock_keys": len(self._seen_unlock_keys),
            "last_unlock_at": self.last_unlock_at.isoformat() if self.last_unlock_at else None,
            "last_cloud_unlock": self._last_unlock_time.isoformat() if self._last_unlock_time else None,
            "record_counts": {
                key: _count_details(data.get(key)) for key in ("records", "alarm_records", "action_records")
            },
        }

    def _select_lock(self, locks: list[dict[str, Any]]) -> dict[str, Any]:
        """Select the configured lock.

        A lock that disappears from the account (unbound, moved to another
        account) used to be reported as an empty dict, so every entity kept
        showing the last known values forever. Failing the poll instead makes
        the entities go unavailable and puts a clear reason in the log.
        """
        for lock in locks:
            if str(lock.get("lockId")) == str(self.lock_id):
                return lock
        raise UpdateFailed(f"Desman lock {self.lock_id} is no longer bound to this account")


def _count_details(records: Any) -> int:
    """Count log details across the day groups of one record list."""
    if not isinstance(records, list):
        return 0
    total = 0
    for day in records:
        if isinstance(day, dict):
            details = day.get("logDetails")
            if isinstance(details, list):
                total += len(details)
    return total


def _merge_current_with_previous(
    current: dict[str, Any],
    previous: dict[str, Any],
) -> dict[str, Any]:
    """Fill missing current fields from the previous successful payload."""
    if not current:
        return dict(previous)
    if not previous:
        return dict(current)

    merged = dict(previous)
    for key, value in current.items():
        previous_value = previous.get(key)
        if isinstance(value, dict) and isinstance(previous_value, dict):
            merged[key] = _merge_current_with_previous(value, previous_value)
        elif value not in (None, ""):
            merged[key] = value
    return merged


def _last_open_record(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Flatten latest open door record detail."""
    return _last_record(records, LOG_TYPE_OPEN_DOOR)


def _last_alarm_record(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Flatten latest alarm record detail."""
    return _last_record(records, LOG_TYPE_ALARM)


def _last_action_record(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Flatten latest action record detail."""
    return _last_record(records, LOG_TYPE_ACTION)


def _last_record(records: list[dict[str, Any]], log_type_int: int) -> dict[str, Any]:
    """Return the first matching detail from the newest-first API response."""
    for day in records:
        day = day or {}
        for detail in day.get("logDetails") or []:
            if str(detail.get("logTypeInt")) != str(log_type_int):
                continue
            result = dict(detail)
            log_date = day.get("logDate")
            log_time = detail.get("logTime")
            if log_date and log_time:
                result["datetime"] = f"{log_date} {log_time}"
            elif log_date:
                result["datetime"] = log_date
            result["dayTag"] = day.get("dayTag")
            result["weekTag"] = day.get("weekTag")
            return result
    return {}


def _last_record_with_picture(records: list[dict[str, Any]], log_type_int: int) -> dict[str, Any]:
    """Return the newest matching record that contains a picture ID."""
    for day in records:
        day = day or {}
        for detail in day.get("logDetails") or []:
            if str(detail.get("logTypeInt")) != str(log_type_int):
                continue
            if not detail.get("pic"):
                continue
            result = dict(detail)
            log_date = day.get("logDate")
            log_time = detail.get("logTime")
            if log_date and log_time:
                result["datetime"] = f"{log_date} {log_time}"
            elif log_date:
                result["datetime"] = log_date
            result["dayTag"] = day.get("dayTag")
            result["weekTag"] = day.get("weekTag")
            return result
    return {}
