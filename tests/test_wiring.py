"""Guard the wiring between the manifest, the platforms and Home Assistant."""

from __future__ import annotations

import json
import pathlib
import re

from homeassistant.components.event import EventEntity
from homeassistant.helpers.restore_state import RestoreEntity

from custom_components.desmanlock import const
from custom_components.desmanlock.diagnostics import TO_REDACT
from custom_components.desmanlock.event import DesmanLockUnlockEvent

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "desmanlock"


def test_every_platform_has_a_module():
    for platform in const.PLATFORMS:
        assert (COMPONENT / f"{platform}.py").is_file(), f"PLATFORMS lists {platform} without a module"


def test_manifest_version_is_semver_and_matches_hacs():
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))

    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert hacs["name"] == manifest["name"]


def test_event_entity_restores_its_last_event():
    # HA restores the last event through EventEntity + RestoreEntity, so the
    # entity must keep inheriting EventEntity (and not re-implement the state).
    assert issubclass(DesmanLockUnlockEvent, EventEntity)
    assert issubclass(DesmanLockUnlockEvent, RestoreEntity)
    assert "extra_restore_state_data" in dir(EventEntity)


def test_diagnostics_redacts_credentials():
    assert const.CONF_PHONE in TO_REDACT
    assert "password" in TO_REDACT
    assert {"token", "accessToken", "sessionId"} <= TO_REDACT
