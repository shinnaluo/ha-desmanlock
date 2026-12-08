"""Behavioural test for the Bluetooth unlock exchange and early cloud calls.

``bluetooth.py`` imports bleak and the HA bluetooth manager, neither of which the
CI install provides, so the modules are stubbed here. The exchange itself runs
against a fake lock that answers one framed notification per write, which is
enough to check the *order* of cloud requests and BLE writes - the thing the
early-command optimisation must not change.
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types

COMPONENT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "desmanlock"


def _stub(name: str, **attrs: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_ble() -> types.ModuleType:
    class _BleakClient:
        pass

    class _OutOfSlotsError(Exception):
        """Stands in for bleak_retry_connector's proxy slot error."""

    async def _establish_connection(**_kwargs: object) -> object:
        return None

    class _ApiClient:
        pass

    _stub("bleak", BleakClient=_BleakClient)
    _stub(
        "bleak_retry_connector",
        establish_connection=_establish_connection,
        BleakOutOfConnectionSlotsError=_OutOfSlotsError,
    )
    _stub(
        "homeassistant.components.bluetooth",
        async_ble_device_from_address=lambda *_args, **_kwargs: None,
        async_discovered_service_info=lambda *_args, **_kwargs: [],
    )
    _stub("custom_components.desmanlock.api", DesmanLockApiClient=_ApiClient)

    spec = importlib.util.spec_from_file_location(
        "custom_components.desmanlock.bluetooth",
        COMPONENT / "bluetooth.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The integration's real api module must stay importable for other tests.
    sys.modules.pop("custom_components.desmanlock.api", None)
    return module


ble = _load_ble()
ble_retry = sys.modules["bleak_retry_connector"]


def _frame(command_id: int, ack: int, data: bytes = b"") -> bytes:
    """Build the framed packet ``_handle_notification`` reassembles."""
    return bytes([0x5A, 0x00, command_id, 0x00, len(data) + 1, ack]) + data + b"\x00\x00"


class _FakeDevice:
    address = "AA:BB:CC:DD:EE:FF"
    name = "LOCK_eeff"


class _FakeClient:
    """A lock that answers every written packet with a framed notification."""

    def __init__(self, rtt: float = 0.02) -> None:
        self.is_connected = True
        self.written: list[bytes] = []
        self.write_times: list[float] = []
        self._callback = None
        self._rtt = rtt

    async def start_notify(self, _characteristic: str, callback) -> None:
        self._callback = callback

    async def write_gatt_char(self, _characteristic: str, chunk: bytes, response: bool = True) -> None:
        await asyncio.sleep(self._rtt)
        self.written.append(bytes(chunk))
        self.write_times.append(asyncio.get_running_loop().time())
        command_id = chunk[2]
        data = b""
        if command_id == 0x68:
            data = bytes(range(32))
        elif command_id == 0x70:
            data = b"\x11\x22\x33\x44\x55\x66\x77\x88"
        elif command_id == 0x71:
            data = b"\x99\xaa"
        self._callback(None, bytearray(_frame(command_id, 0, data)))

    async def disconnect(self) -> None:
        self.is_connected = False

    async def stop_notify(self, _characteristic: str) -> None:
        return None


class _FakeApi:
    """Cloud client that records when each command was requested."""

    def __init__(self, fail_secret: int = 0) -> None:
        self.calls: list[tuple[str, float]] = []
        self.secret_calls = 0
        self._fail_secret = fail_secret

    def _log(self, name: str) -> None:
        self.calls.append((name, asyncio.get_running_loop().time()))

    def started(self, name: str) -> float:
        return next(at for call, at in self.calls if call == name)

    async def async_phone_open_control_state(self, _lock_id: str) -> bool:
        return True

    async def async_lock_protocol_config(self, *_args: object) -> dict:
        return {"lockBaseInfo": {"openDoorEncryType": "ID2"}, "cipherState": 1}

    async def async_id2_enable_command(self, *_args: object) -> dict:
        self._log("enable")
        return {"command": _frame(0x61, 0).hex()}

    async def async_id2_command_option(self, *_args, **_kwargs: object) -> dict:
        self._log("option")
        return {"command": _frame(0x65, 0).hex()}

    async def async_id2_token_r1_command(self, *_args: object) -> dict:
        self._log("token")
        return {"command": _frame(0x68, 0).hex()}

    async def async_id2_verify_r1_command(self, *_args: object) -> dict:
        self._log("verify")
        return {"command": _frame(0x69, 0).hex()}

    async def async_open_door_secret(self, _lock_id: str, _lock_mac: str) -> dict:
        self._log("secret")
        self.secret_calls += 1
        if self._fail_secret:
            self._fail_secret -= 1
            raise RuntimeError("cloud hiccup")
        return {"command": _frame(0x70, 0).hex()}

    async def async_open_door_command(self, **_kwargs: object) -> dict:
        self._log("unlock")
        return {"command": _frame(0x71, 0).hex()}

    async def async_id2_decrypt_lock_data(self, _lock_mac: str, packet: bytes) -> bytes:
        return packet


def _lock(api: _FakeApi, client: _FakeClient) -> object:
    instance = ble.DesmanBluetoothLock(
        None,
        api,
        {"lockId": "42", "lockMac": "AA:BB:CC:DD:EE:FF", "lockType": "T1"},
        {"lockMac": "AA:BB:CC:DD:EE:FF", "meterType": "M1", "softwareVersion": "1.0"},
        {},
    )
    instance._client = client
    return instance


def test_unlock_writes_the_same_packets_in_the_same_order():
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi()
        await _lock(api, client).async_unlock(_FakeDevice())
        assert [chunk[2] for chunk in client.written] == [0x61, 0x65, 0x68, 0x69, 0x70, 0x71]

    asyncio.run(scenario())


def test_early_commands_overlap_the_bluetooth_steps():
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi()
        await _lock(api, client).async_unlock(_FakeDevice())
        # Both are requested before the packet they belong to is written, so
        # their round trips overlap the handshake instead of following it.
        first_enable_write = client.write_times[client.written.index(next(c for c in client.written if c[2] == 0x61))]
        first_option_write = client.write_times[client.written.index(next(c for c in client.written if c[2] == 0x65))]
        assert api.started("secret") < first_enable_write
        assert api.started("token") < first_option_write

    asyncio.run(scenario())


def test_a_failed_early_call_is_requested_again():
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi(fail_secret=1)
        await _lock(api, client).async_unlock(_FakeDevice())
        assert api.secret_calls == 2
        assert client.written[4][2] == 0x70

    asyncio.run(scenario())


def test_the_switch_restores_the_sequential_behaviour():
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi()
        lock = _lock(api, client)
        ble.BLE_EARLY_CLOUD_COMMANDS = False
        try:
            coro = api.async_open_door_secret("42", "AA:BB:CC:DD:EE:FF")
            assert lock._speculate(coro) is None
            assert coro.cr_frame is None, "the unused coroutine was left unawaited"
            await lock.async_unlock(_FakeDevice())
        finally:
            ble.BLE_EARLY_CLOUD_COMMANDS = True
        # Without speculation every cloud call follows the BLE step before it.
        assert api.started("secret") > api.started("verify")

    asyncio.run(scenario())


def test_diagnostics_report_the_phases_of_the_last_unlock():
    # The timing is the only way to tell an early command from a coincidence
    # without watching a live log, so it has to survive a normal press.
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi()
        lock = _lock(api, client)
        await lock.async_unlock(_FakeDevice())
        report = lock.diagnostics()
        assert report["early_cloud_commands"] is True
        assert report["protocol_cache"] == "ID2"
        timing = report["last_unlock"]
        for phase in ("prepare", "connect", "handshake", "challenge", "unlock"):
            assert f"{phase}_ms" in timing, phase
            assert timing[f"{phase}_ms"] >= 0
        assert timing["total_ms"] >= timing["unlock_ms"]
        assert "failed" not in timing

    asyncio.run(scenario())


def test_a_failed_unlock_leaves_the_phases_it_reached():
    async def scenario() -> None:
        class _BrokenApi(_FakeApi):
            async def async_id2_command_option(self, *_args, **_kwargs: object) -> dict:
                raise RuntimeError("cloud says no")

        client = _FakeClient()
        lock = _lock(_BrokenApi(), client)
        try:
            await lock.async_unlock(_FakeDevice())
        except Exception:
            pass
        else:
            raise AssertionError("the unlock should have failed")
        timing = lock.diagnostics()["last_unlock"]
        assert timing["failed"] == 1.0
        assert "handshake_ms" not in timing
        assert timing["total_ms"] > 0

    asyncio.run(scenario())


def test_a_full_proxy_slot_is_reported_as_its_own_error():
    # Every ESPHome proxy has a fixed number of concurrent connections. The
    # library reports a full slot as a plain connect failure, which reads as
    # "the lock is asleep" and sends the user to the door for nothing.
    async def scenario() -> None:
        client = _FakeClient()
        api = _FakeApi()
        lock = _lock(api, client)
        lock._client = None

        async def _no_slot(**_kwargs: object) -> object:
            raise ble_retry.BleakOutOfConnectionSlotsError("no free slot")

        ble.establish_connection = _no_slot
        try:
            await lock.async_unlock(_FakeDevice())
        except ble.HomeAssistantError as err:
            assert err.translation_key == "ble_no_slots"
        else:
            raise AssertionError("a full proxy slot was swallowed")

    asyncio.run(scenario())


def test_locate_waits_for_an_advertisement_that_arrives_after_the_press():
    # The keypad wakes the lock, the proxy forwards the advertisement a
    # moment later: a lookup that only asks once fails right at the door.
    async def scenario() -> None:
        lock = ble.DesmanBluetoothLock(
            object(),
            _FakeApi(),
            {"lockId": "42", "lockMac": "AA:BB:CC:DD:EE:FF"},
            {},
            {},
        )
        calls = {"count": 0}

        def _late_lookup(_hass: object, _lock_mac: str) -> object | None:
            calls["count"] += 1
            return _FakeDevice() if calls["count"] > 6 else None

        ble._find_desman_device = _late_lookup
        device = await lock._async_locate_device(None, "AA:BB:CC:DD:EE:FF")
        assert device is not None
        assert calls["count"] > 6

    asyncio.run(scenario())


def test_locate_gives_up_within_the_grace_window():
    async def scenario() -> None:
        lock = ble.DesmanBluetoothLock(
            object(),
            _FakeApi(),
            {"lockId": "42", "lockMac": "AA:BB:CC:DD:EE:FF"},
            {},
            {},
        )
        ble._find_desman_device = lambda _hass, _mac: None
        ble.ADV_GRACE_SECONDS = 0.12
        started = asyncio.get_running_loop().time()
        try:
            assert await lock._async_locate_device(None, "AA:BB:CC:DD:EE:FF") is None
        finally:
            ble.ADV_GRACE_SECONDS = 1.2
        assert asyncio.get_running_loop().time() - started < 0.6

    asyncio.run(scenario())
