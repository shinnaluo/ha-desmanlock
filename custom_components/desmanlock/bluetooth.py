"""Bluetooth transport for Desman locks."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic, perf_counter
from typing import Any

from bleak import BleakClient
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .api import DesmanLockApiClient
from .const import BLE_EARLY_CLOUD_COMMANDS, DOMAIN

try:  # pragma: no cover - depends on the installed library release
    from bleak_retry_connector import BleakOutOfConnectionSlotsError
except ImportError:  # older releases report a full proxy slot as a plain error

    class BleakOutOfConnectionSlotsError(Exception):
        """Placeholder so the proxy-slot branch below stays importable."""


WRITE_CHARACTERISTIC = "0000ffe9-0000-1000-8000-00805f9b34fb"
NOTIFY_CHARACTERISTIC = "0000ffe4-0000-1000-8000-00805f9b34fb"
RESPONSE_TIMEOUT = 15
# Keep a failed unlock responsive: the button call blocks until every connect
# attempt has finished, so a long per-attempt timeout multiplied by the retry
# count turns a sleeping lock into a minute-long stall with no feedback in the
# UI. Over a Bluetooth proxy a wake-on-touch lock either connects within a
# couple of seconds or the advertisement is not there at all, so a short
# timeout with two attempts covers the real cases; pressing again is cheap.
CONNECTION_TIMEOUT = 15
CONNECT_ATTEMPTS = 2
# Home Assistant's bluetooth manager only knows a lock while an advertisement
# for it is inside its history. The lock starts advertising the moment the
# keypad is touched, and an ESPHome proxy needs a moment to receive it and
# forward it over Wi-Fi, so a press that lands just before the advertisement
# would otherwise fail instantly as "out of range". Waiting this long for the
# advertisement costs nothing in the normal case (it is already cached) and
# avoids the "press twice" experience.
ADV_GRACE_SECONDS = 1.2
ADV_POLL_INTERVAL = 0.05

_LOGGER = logging.getLogger(__name__)


class DesmanBleakClient(BleakClient):
    """Bleak client with a longer timeout for weak, briefly awake locks."""

    async def connect(self, **kwargs: Any) -> bool:
        """Connect using the Desman-specific timeout."""
        kwargs["timeout"] = CONNECTION_TIMEOUT
        return await super().connect(**kwargs)


class DesmanBluetoothLock:
    """Execute the two-step encrypted unlock exchange used by the app."""

    def __init__(
        self,
        hass: HomeAssistant | None,
        api: DesmanLockApiClient,
        lock: dict[str, Any],
        detail: dict[str, Any],
        detail_config: dict[str, Any] | None = None,
    ) -> None:
        self._hass = hass
        self._api = api
        self._lock = lock
        self._detail = detail
        self._detail_config = detail_config or {}
        self._client: DesmanBleakClient | None = None
        self._operation_lock = asyncio.Lock()
        self._id2_cipher_state = False
        # (cache key, cipher state, protocol) for the protocol config call. The
        # answer is a pure function of meter type and firmware version, so it
        # only needs to be fetched again when the lock's firmware changes - or
        # after an unlock failed, in case the account's encryption setting was
        # changed in the app behind our back. Clear on failure, never on time.
        self._protocol_cache: tuple[str, bool, str] | None = None
        # One notification subscription per connection. The lock answers on a
        # single characteristic; subscribing and unsubscribing around every
        # packet cost two extra GATT round trips per step, and an ID2 unlock
        # runs six to eight steps.
        self._notify_client: Any | None = None
        self._pending_response: asyncio.Future[bytes] | None = None
        self._received = bytearray()
        # Cloud packets started ahead of the BLE step that consumes them. They
        # are cancelled if the exchange is torn down before any of them is
        # awaited, so a failed press leaves no request running behind it.
        self._speculative: set[asyncio.Task[dict[str, Any]]] = set()
        # Phase durations of the most recent press, in milliseconds. Reported
        # through diagnostics so a slow or failing unlock can be diagnosed from
        # the UI instead of from a live log.
        self._last_timing: dict[str, float] = {}

    def update_data(
        self,
        lock: dict[str, Any],
        detail: dict[str, Any],
        detail_config: dict[str, Any],
    ) -> None:
        """Update cloud data without dropping a live GATT connection."""
        self._lock = lock
        self._detail = detail
        self._detail_config = detail_config

    def diagnostics(self) -> dict[str, Any]:
        """Return BLE state for the diagnostics download (no MAC address)."""
        client = self._client
        return {
            "client_connected": bool(client is not None and client.is_connected),
            "has_lock_data": bool(self._lock),
            "has_detail": bool(self._detail),
            "cipher_state_ready": self._id2_cipher_state,
            "early_cloud_commands": BLE_EARLY_CLOUD_COMMANDS,
            "connect_attempts": CONNECT_ATTEMPTS,
            "connect_timeout_s": CONNECTION_TIMEOUT,
            "adv_grace_s": ADV_GRACE_SECONDS,
            "protocol_cache": None if self._protocol_cache is None else self._protocol_cache[2],
            "last_unlock": dict(self._last_timing),
        }

    async def async_close(self) -> None:
        """Close the persistent Bluetooth connection."""
        self._cancel_speculation()
        client, self._client = self._client, None
        if client is not None and client.is_connected:
            await client.disconnect()

    def _speculate(self, call: Any) -> asyncio.Task[dict[str, Any]] | None:
        """Start a cloud call early, without waiting for its answer."""
        if not BLE_EARLY_CLOUD_COMMANDS:
            # Drop the coroutine we were handed instead of leaving it unawaited.
            call.close()
            return None
        task: asyncio.Task[dict[str, Any]] = asyncio.create_task(call)
        self._speculative.add(task)
        task.add_done_callback(self._speculation_done)
        return task

    def _speculation_done(self, task: asyncio.Task[dict[str, Any]]) -> None:
        """Forget a speculative call and swallow an exception nobody awaited."""
        self._speculative.discard(task)
        if not task.cancelled():
            # Retrieving it here keeps the event loop quiet; a later await still
            # re-raises the same exception, which _async_prefetch_or_call turns
            # into a plain retry.
            task.exception()

    def _cancel_speculation(self) -> None:
        """Drop speculative calls whose answer will not be used after all."""
        for task in list(self._speculative):
            task.cancel()
        self._speculative.clear()

    async def _async_prefetch_or_call(
        self,
        task: asyncio.Task[dict[str, Any]] | None,
        call: Any,
    ) -> dict[str, Any]:
        """Take a speculative answer, or ask the cloud again if it failed."""
        if task is None:
            return await call()
        try:
            return await task
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.debug("Early cloud command failed, requesting it again", exc_info=True)
            return await call()

    def _disconnected(self, client: DesmanBleakClient) -> None:
        """Forget a connection dropped by the lock."""
        if self._client is client:
            self._client = None
        if self._notify_client is client:
            self._notify_client = None
        # A drop in the middle of an exchange would otherwise sit on the
        # RESPONSE_TIMEOUT before the button reports anything; fail the pending
        # read at once instead.
        future = self._pending_response
        if future is not None and not future.done():
            future.set_exception(_error("ble_no_response"))
        _LOGGER.debug("Desman lock disconnected")

    async def async_unlock(self, ble_device: Any | None = None) -> None:
        """Exchange the challenge and send the encrypted unlock command."""
        async with self._operation_lock:
            try:
                await self._async_unlock(ble_device)
            except Exception:
                self._last_timing["failed"] = 1.0
                # A rejected challenge or a cloud error in the middle of the
                # exchange leaves the socket open and ``self._client`` set. The
                # next press would then "reuse" a connection the lock already
                # dropped and fail again; close it so every attempt starts from
                # a fresh connection.
                self._protocol_cache = None
                await self._async_reset_connection()
                raise

    async def _async_reset_connection(self) -> None:
        """Drop the cached client and close it if it is still connected."""
        self._cancel_speculation()
        client, self._client = self._client, None
        self._notify_client = None
        self._pending_response = None
        self._received.clear()
        if client is None:
            return
        try:
            if client.is_connected:
                await client.disconnect()
        except Exception:
            _LOGGER.debug("Failed to close Desman BLE client", exc_info=True)

    async def _async_unlock(self, ble_device: Any | None = None) -> None:
        """Execute one unlock while holding the operation lock."""
        lock_id = str(self._lock.get("lockId") or self._detail.get("lockId") or "")
        lock_mac = str(self._detail.get("lockMac") or self._lock.get("lockMac") or "").upper()
        if not lock_id or not lock_mac:
            raise _error("lock_unavailable")

        started = perf_counter()
        mark_at = started
        timing: dict[str, float] = {}
        self._last_timing = timing

        def mark(phase: str) -> None:
            """Record the milliseconds spent since the previous mark."""
            nonlocal mark_at
            now = perf_counter()
            timing[f"{phase}_ms"] = round((now - mark_at) * 1000, 1)
            timing["total_ms"] = round((now - started) * 1000, 1)
            mark_at = now

        _LOGGER.debug("Running Desman phone unlock preflight for lock %s", lock_id)
        client = self._client
        if client is not None and not client.is_connected:
            self._client = None
            client = None

        # None of these three needs the GATT link and none of them needs another
        # one's answer, so they run together: the cloud preflight, the protocol
        # config (served from cache unless the firmware changed) and the device
        # lookup - including the short wait for a fresh advertisement. Run one
        # after another as before, every press paid two cloud round trips
        # *before* it even started looking for the lock.
        if client is None:
            locate = self._async_locate_device(ble_device, lock_mac)
        else:
            locate = asyncio.sleep(0, result=None)
        preflight, protocol_result, located = await asyncio.gather(
            self._api.async_phone_open_control_state(lock_id),
            self._async_protocol(lock_mac),
            locate,
            return_exceptions=True,
        )
        for result in (preflight, protocol_result):
            if isinstance(result, BaseException):
                raise result
        ble_device = None if isinstance(located, BaseException) else located
        if not preflight:
            raise _error("phone_unlock_blocked")
        protocol = protocol_result
        _LOGGER.debug(
            "Starting Desman Bluetooth unlock: lock_id=%s lock_mac=%s lock_type=%s",
            lock_id,
            lock_mac,
            self._lock.get("lockType") or self._detail.get("type"),
        )
        if client is not None:
            _LOGGER.debug("Reusing persistent connection to Desman lock %s", lock_mac)
        if client is None and ble_device is None:
            raise _error("lock_out_of_range", lock_mac=lock_mac)
        mark("prepare")

        # The ID2 enable packet only depends on the protocol config, which the
        # gather above has already resolved, so it can be in flight while the
        # GATT link is being established (a second or more on a sleeping lock)
        # instead of being fetched after it.
        enable_task = (
            self._speculate(self._api.async_id2_enable_command(lock_mac, self._id2_cipher_state))
            if protocol == "ID2"
            else None
        )

        if client is None:
            _LOGGER.debug(
                "Connecting to Desman lock: address=%s name=%s",
                ble_device.address,
                ble_device.name,
            )
            try:
                client = await establish_connection(
                    client_class=DesmanBleakClient,
                    device=ble_device,
                    name=f"Desman lock {lock_mac}",
                    disconnected_callback=self._disconnected,
                    # Two attempts instead of the library's four: each attempt
                    # costs the full CONNECTION_TIMEOUT on a lock that never
                    # answers, and four of them read as a frozen button.
                    max_attempts=CONNECT_ATTEMPTS,
                )
            except BleakOutOfConnectionSlotsError as err:
                # Specific to Bluetooth proxies: every ESPHome proxy has a
                # fixed number of concurrent connections, and a full slot is
                # reported as a plain connect failure otherwise.
                _LOGGER.warning("Desman lock %s: the Bluetooth proxy has no free connection slot", lock_mac)
                raise _error("ble_no_slots") from err
            except Exception as err:
                # A sleeping or out-of-range lock is a normal failure, not a
                # bug: a warning with the error type is enough, the traceback
                # stays at debug level so the log is not flooded with them.
                _LOGGER.warning("Could not connect to Desman lock %s: %s", lock_mac, type(err).__name__)
                _LOGGER.debug("Connect failure detail", exc_info=True)
                raise _error("ble_connect_failed", error=type(err).__name__) from err
            self._client = client
            _LOGGER.debug("Connected persistently to Desman lock %s", lock_mac)
        mark("connect")

        if protocol == "ID2":
            # The challenge command is the same cloud request either way; ask
            # for it now so its round trip overlaps the ID2 handshake (three to
            # six BLE exchanges) instead of following it.
            secret_task = self._speculate(self._api.async_open_door_secret(lock_id, lock_mac))
            await self._async_id2_prepare(client, lock_mac, enable_task)
        else:
            secret_task = None
        mark("handshake")

        secret_data = await self._async_prefetch_or_call(
            secret_task, lambda: self._api.async_open_door_secret(lock_id, lock_mac)
        )
        challenge_command = _command_bytes(secret_data)
        _LOGGER.debug(
            "Sending BLE challenge command: length=%s command=0x%02X",
            len(challenge_command),
            challenge_command[2] if len(challenge_command) > 2 else challenge_command[0],
        )
        challenge_reply = await self._async_write_and_wait(client, challenge_command)
        if protocol == "ID2":
            challenge_reply = await self._api.async_id2_decrypt_lock_data(lock_mac, challenge_reply)
        challenge_ack = challenge_reply[5] if len(challenge_reply) > 5 else -1
        _LOGGER.debug(
            "Received BLE challenge response: length=%s command=%s ack=%s",
            len(challenge_reply),
            f"0x{challenge_reply[2]:02X}" if len(challenge_reply) > 2 else "unknown",
            challenge_ack,
        )
        mark("challenge")
        if challenge_ack != 0:
            raise _error("challenge_rejected", ack=challenge_ack)
        # LockBleUtils' default response-data mode passes the analyzer's data
        # area (without frame header, ACK, and CRC) to the standard opener.
        secret_reply = _response_data(challenge_reply)
        if protocol == "DH" and len(challenge_reply) > 4 and challenge_reply[2] == 0x70:
            secret_reply = challenge_reply[:4]
        _LOGGER.debug(
            "Extracted BLE challenge secret: protocol=%s length=%s",
            protocol,
            len(secret_reply),
        )
        command_data = await self._api.async_open_door_command(
            lock_mac=lock_mac,
            lock_secret=secret_reply.hex().upper(),
            use_dh_secret=protocol == "DH",
            lock_type=str(self._lock.get("lockType") or self._detail.get("type") or ""),
            lock_user_id=_first_value(
                self._lock,
                self._detail,
                keys=("lockUserId", "userId"),
            ),
            lock_temp_user_id=_first_value(
                self._lock,
                self._detail,
                keys=("lockTempUserId", "tempUserId"),
            ),
        )
        unlock_command = _command_bytes(command_data)
        _LOGGER.debug(
            "Sending BLE unlock command: protocol=%s length=%s command=0x%02X",
            protocol,
            len(unlock_command),
            unlock_command[2] if len(unlock_command) > 2 else unlock_command[0],
        )
        unlock_reply = await self._async_write_and_wait(client, unlock_command)
        if protocol == "ID2":
            unlock_reply = await self._api.async_id2_decrypt_lock_data(lock_mac, unlock_reply)
        unlock_ack = unlock_reply[5] if len(unlock_reply) > 5 else -1
        _LOGGER.debug(
            "Received BLE unlock response: length=%s command=%s ack=%s",
            len(unlock_reply),
            f"0x{unlock_reply[2]:02X}" if len(unlock_reply) > 2 else "unknown",
            unlock_ack,
        )
        if len(unlock_reply) < 8 or unlock_reply[2] != unlock_command[2]:
            raise _error("invalid_unlock_response")
        mark("unlock")
        if unlock_ack != 0:
            raise _error("unlock_rejected", ack=unlock_ack)

    async def _async_locate_device(self, ble_device: Any | None, lock_mac: str) -> Any | None:
        """Return a connectable device from HA's manager, waiting briefly for an ad.

        Inside Home Assistant ``bleak.BleakScanner`` is replaced by
        ``habluetooth``'s wrapper, whose ``find_device_by_filter`` is a single
        sweep of the already-discovered devices: it never starts a scan and
        ignores its timeout. A lock therefore appears here only if some
        scanner - the local adapter or an ESPHome proxy - has forwarded an
        advertisement for it recently. Waiting ``ADV_GRACE_SECONDS`` for that
        advertisement is the only thing an integration can actually do: the
        proxies scan continuously on their own.
        """
        if ble_device is not None:
            return ble_device
        if self._hass is None:
            return None
        found = _find_desman_device(self._hass, lock_mac)
        if found is not None:
            return found
        _LOGGER.debug(
            "Desman lock %s has no advertisement yet (name suffix %s), waiting up to %ss",
            lock_mac,
            _lock_name_suffix(lock_mac),
            ADV_GRACE_SECONDS,
        )
        deadline = monotonic() + ADV_GRACE_SECONDS
        while monotonic() < deadline:
            await asyncio.sleep(ADV_POLL_INTERVAL)
            found = _find_desman_device(self._hass, lock_mac)
            if found is not None:
                _LOGGER.debug("Desman lock %s advertised after waiting", lock_mac)
                return found
        _LOGGER.debug("No advertisement for Desman lock %s arrived", lock_mac)
        return None

    async def _async_protocol(self, lock_mac: str) -> str:
        """Select the app protocol from current device capabilities."""
        meter_type = str(self._detail.get("meterType") or self._lock.get("meterType") or "")
        firmware = str(self._detail.get("softwareVersion") or self._lock.get("softwareVersion") or "")
        cache_key = f"{meter_type}|{firmware}"
        if self._protocol_cache is not None and self._protocol_cache[0] == cache_key:
            _cached_key, cipher_state, protocol = self._protocol_cache
            self._id2_cipher_state = cipher_state
            _LOGGER.debug(
                "Reusing cached Desman unlock protocol: protocol=%s cipher_state=%s",
                protocol,
                cipher_state,
            )
            return protocol
        config = await self._api.async_lock_protocol_config(lock_mac, meter_type, firmware)
        base_info = config.get("lockBaseInfo") or {}
        encryption = str(base_info.get("openDoorEncryType") or "").upper()
        cipher_state = config.get("cipherState")
        self._id2_cipher_state = cipher_state is True or str(cipher_state) == "1"
        protocol = (
            "ID2"
            if encryption == "ID2"
            else ("DH" if encryption == "DH" or config.get("cipherType") == 3 else "STANDARD")
        )
        self._protocol_cache = (cache_key, self._id2_cipher_state, protocol)
        _LOGGER.debug(
            "Selected Desman unlock protocol: protocol=%s encryption=%s "
            "encryption_lock=%s cipher_type=%s cipher_state=%s",
            protocol,
            encryption or "unknown",
            base_info.get("encryptionLock"),
            config.get("cipherType"),
            config.get("cipherState"),
        )
        return protocol

    async def _async_id2_prepare(
        self,
        client: Any,
        lock_mac: str,
        enable_task: asyncio.Task[dict[str, Any]] | None = None,
    ) -> None:
        """Run the LockOpenId2 enable, activation and authentication tasks."""
        _LOGGER.debug(
            "Starting ID2 preparation: lock_mac=%s cipher_state=%s",
            lock_mac,
            self._id2_cipher_state,
        )
        enable_data = await self._async_prefetch_or_call(
            enable_task, lambda: self._api.async_id2_enable_command(lock_mac, self._id2_cipher_state)
        )
        enable = _command_bytes(enable_data)
        await self._async_id2_exchange(client, enable, "enable")
        if not self._id2_cipher_state:
            return

        # Same idea one step further down: the R1 challenge only needs the MAC,
        # so it can be fetched while the 0x65/0x66 state machine runs. Its BLE
        # write still happens last, in the original order.
        token_task = self._speculate(self._api.async_id2_token_r1_command(lock_mac))
        await self._async_lock_open_id2(client, lock_mac)
        await self._async_id2_authenticate(client, lock_mac, token_task)
        _LOGGER.debug("LockOpenId2 authentication completed for %s", lock_mac)

    async def _async_id2_authenticate(
        self,
        client: Any,
        lock_mac: str,
        token_task: asyncio.Task[dict[str, Any]] | None = None,
    ) -> None:
        """Run Id2Helper.id2Authentication's 0x68/0x69 exchange."""
        token_data = await self._async_prefetch_or_call(
            token_task, lambda: self._api.async_id2_token_r1_command(lock_mac)
        )
        token_r1 = _command_bytes(token_data)
        reply = await self._async_id2_exchange(client, token_r1, "token-r1")
        # The native OnXIAODILockId2Listener exposes the 32 binary response
        # bytes as a 64-character hexadecimal string before splitting it.
        token_response = _response_data(reply).hex().upper()
        if len(token_response) != 64:
            raise _error("id2_token_length", length=len(token_response))
        verify = _command_bytes(
            await self._api.async_id2_verify_r1_command(lock_mac, token_response[:32], token_response[32:])
        )
        await self._async_id2_exchange(client, verify, "verify-r1")

    async def _async_lock_open_id2(self, client: Any, lock_mac: str) -> None:
        """Execute LockOpenId2.createId2Task's 0x65/0x66 state machine."""
        auth_code = ""
        id2 = ""
        for attempt in range(6):
            command = _command_bytes(await self._api.async_id2_command_option(lock_mac, auth_code=auth_code, id2=id2))
            command_id = command[2] if len(command) > 2 else -1
            if command_id not in (0x65, 0x66):
                raise _error("id2_unsupported_command", command=f"0x{command_id:02X}")
            reply = await self._async_id2_exchange(client, command, f"open-option-{command_id:02x}")
            ack = reply[5]
            data = _response_data(reply)
            if command_id == 0x66:
                if auth_code:
                    raise _error("id2_duplicate_command")
                auth_code = _response_text(reply, "ID2 authentication code")
                _LOGGER.debug(
                    "LockOpenId2 received authentication code: length=%s",
                    len(data),
                )
                continue

            # XIAODIBLEReceived accepts ACK 0, or ACK 1 with 24 data bytes.
            # LockOpenId2 repeats createId2Task only for callback result 2;
            # that callback stores the returned ID2 for the next option call.
            if ack == 0:
                return
            if ack == 1 and len(data) == 24:
                id2 = _response_text(reply, "ID2 identifier")
                _LOGGER.debug(
                    "LockOpenId2 received ID2 identifier: length=%s attempt=%s",
                    len(data),
                    attempt + 1,
                )
                continue
            raise _error("id2_command_failed", ack=ack, data_length=len(data))
        raise _error("id2_retry_limit")

    async def _async_id2_exchange(self, client: Any, command: bytes, step: str) -> bytes:
        """Send one ID2 command and validate its framed response."""
        command_id = command[2] if len(command) > 2 else -1
        _LOGGER.debug(
            "Sending ID2 %s command: command=0x%02X length=%s",
            step,
            command_id,
            len(command),
        )
        reply = await self._async_write_and_wait(client, command)
        ack = reply[5] if len(reply) > 5 else -1
        _LOGGER.debug(
            "Received ID2 %s response: command=%s ack=%s data_length=%s",
            step,
            f"0x{reply[2]:02X}" if len(reply) > 2 else "unknown",
            ack,
            len(_response_data(reply)),
        )
        if ack not in (0, 1, 2):
            raise _error("id2_step_failed", step=step, ack=ack)
        return reply

    def _handle_notification(self, _sender: Any, data: bytearray) -> None:
        """Feed one notification into the waiting exchange."""
        future = self._pending_response
        if future is None or future.done():
            return
        self._received.extend(data)
        if len(self._received) < 5:
            return
        expected_length = int.from_bytes(self._received[3:5], "big") + 7
        if len(self._received) >= expected_length:
            future.set_result(bytes(self._received[:expected_length]))

    async def _async_ensure_notify(self, client: Any) -> None:
        """Subscribe to the lock's response characteristic once per connection."""
        if self._notify_client is client and client.is_connected:
            return
        await client.start_notify(NOTIFY_CHARACTERISTIC, self._handle_notification)
        self._notify_client = client
        _LOGGER.debug("Enabled notifications on %s", NOTIFY_CHARACTERISTIC)

    async def _async_write_and_wait(self, client: Any, command: bytes) -> bytes:
        """Write one app-generated packet and collect its complete notification."""
        await self._async_ensure_notify(client)
        loop = asyncio.get_running_loop()
        # Drop anything the lock pushed after the previous exchange, so a late
        # duplicate cannot be mistaken for this command's answer.
        self._received.clear()
        response: asyncio.Future[bytes] = loop.create_future()
        self._pending_response = response
        try:
            for offset in range(0, len(command), 20):
                chunk = command[offset : offset + 20]
                _LOGGER.debug(
                    "Writing BLE chunk: offset=%s length=%s total=%s",
                    offset,
                    len(chunk),
                    len(command),
                )
                await client.write_gatt_char(WRITE_CHARACTERISTIC, chunk, response=True)
            return await asyncio.wait_for(response, RESPONSE_TIMEOUT)
        except Exception as err:
            self._notify_client = None
            if self._client is client:
                self._client = None
            try:
                if client.is_connected:
                    await client.disconnect()
            except Exception:
                _LOGGER.debug("Failed to disconnect Desman BLE client", exc_info=True)
            if isinstance(err, TimeoutError):
                raise _error("ble_no_response") from err
            if isinstance(err, HomeAssistantError):
                raise
            raise _error("ble_transport_error", error=type(err).__name__) from err
        finally:
            if self._pending_response is response:
                self._pending_response = None


def _error(translation_key: str, **placeholders: Any) -> HomeAssistantError:
    """Build a HomeAssistantError whose message is translated by the frontend."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=translation_key,
        translation_placeholders={key: str(value) for key, value in placeholders.items()},
    )


def _command_bytes(data: dict[str, Any]) -> bytes:
    """Extract the hexadecimal command returned by either command endpoint."""
    command = data.get("command") or data.get("cmd") or data.get("hex")
    if not isinstance(command, str):
        raise _error("missing_command")
    try:
        command_bytes = bytes.fromhex(command.replace(" ", ""))
    except ValueError as err:
        raise _error("invalid_command_hex") from err
    if not command_bytes:
        raise _error("empty_command")
    return command_bytes


def _first_value(*sources: dict[str, Any], keys: tuple[str, ...]) -> str:
    """Return the first non-empty value for any key from ordered sources."""
    for source in sources:
        for key in keys:
            value = source.get(key)
            if value is not None and value != "":
                return str(value)
    return ""


def _response_data(packet: bytes) -> bytes:
    """Extract the protocol data area (after command, length and ACK)."""
    if len(packet) < 7:
        return b""
    # The two-byte payload length includes the one-byte ACK at packet[5].
    data_length = max(0, int.from_bytes(packet[3:5], "big") - 1)
    return packet[6 : 6 + data_length]


def _response_text(packet: bytes, description: str) -> str:
    """Decode an ID2 response data area as the SDK's UTF-8 String does."""
    try:
        value = _response_data(packet).decode("utf-8")
    except UnicodeDecodeError as err:
        raise _error("invalid_utf8", description=description) from err
    if not value:
        raise _error("empty_response", description=description)
    return value


def _lock_name_suffix(lock_mac: str) -> str:
    """Return the suffix used by LOCK_xxxx advertisements."""
    return lock_mac.replace(":", "").replace("-", "")[-4:].lower()


def _find_desman_device(hass: HomeAssistant, lock_mac: str) -> Any | None:
    """Return a connectable device for the lock from HA's bluetooth manager.

    ``connectable=True`` is the point of this call: the manager keeps a
    separate history for advertisements that came from a source able to open
    a connection (a local adapter or a Bluetooth proxy). Taking a device from
    the non-connectable history yields an address no proxy will connect to.
    """
    ble_device = bluetooth.async_ble_device_from_address(hass, lock_mac, connectable=True)
    if ble_device is not None:
        return ble_device
    return _ha_device_by_lock_name(hass, lock_mac)


def _matches_lock_advertisement(
    lock_mac: str,
    address: str,
    name: str | None,
    rssi: int | None = None,
) -> bool:
    """Match either the cloud MAC or Desman's LOCK_<MAC suffix> name."""
    normalized_address = address.upper().replace("-", ":")
    normalized_name = (name or "").lower()
    matched = normalized_address == lock_mac.upper() or normalized_name == (f"lock_{_lock_name_suffix(lock_mac)}")
    if matched:
        _LOGGER.debug(
            "Matched Desman BLE advertisement: address=%s name=%s rssi=%s",
            address,
            name,
            rssi,
        )
    return matched


def _ha_device_by_lock_name(hass: HomeAssistant, lock_mac: str) -> Any | None:
    """Find a HA-cached BLE device using Desman's stable advertisement name."""
    for service_info in bluetooth.async_discovered_service_info(hass, connectable=True):
        if _matches_lock_advertisement(
            lock_mac,
            service_info.address,
            service_info.name,
            service_info.rssi,
        ):
            _LOGGER.debug(
                "Using HA Bluetooth discovery match for %s: address=%s name=%s",
                lock_mac,
                service_info.address,
                service_info.name,
            )
            return service_info.device
    return None
