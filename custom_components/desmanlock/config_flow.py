"""Config flow for Desman Lock integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers import selector
import voluptuous as vol

from .api import DesmanLockApiClient, DesmanLockApiError
from .exceptions import DesmanLockAuthError, DesmanLockResponseError
from .const import (
    CONF_LOCK_ID,
    CONF_PHONE,
    CONF_REGION_ID,
    CONF_UNLOCK_HOLD_SECONDS,
    DEFAULT_REGION_ID,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_UNLOCK_HOLD_SECONDS,
    DOMAIN,
)


class DesmanLockConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Desman Lock."""

    VERSION = 3

    def __init__(self) -> None:
        """Initialize config flow."""
        self._user_input: dict[str, Any] = {}
        self._locks: list[dict[str, Any]] = []
        self._reauth_entry: ConfigEntry | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle account input."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(
                user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            )
            user_input[CONF_UNLOCK_HOLD_SECONDS] = int(
                user_input.get(
                    CONF_UNLOCK_HOLD_SECONDS, DEFAULT_UNLOCK_HOLD_SECONDS
                )
            )
            api = DesmanLockApiClient(
                phone=user_input[CONF_PHONE],
                password=user_input[CONF_PASSWORD],
                region_id=user_input.get(CONF_REGION_ID, DEFAULT_REGION_ID),
            )
            try:
                await api.async_login()
                self._locks = await api.async_lock_list()
                self._locks = [
                    lock
                    for lock in self._locks
                    if lock.get("lockId") not in (None, "")
                ]
            except DesmanLockAuthError:
                errors["base"] = "invalid_auth"
            except DesmanLockResponseError:
                # The cloud answered but refused for a reason that is not the
                # password (rate limit, risk control, server error).
                errors["base"] = "cloud_rejected"
            except DesmanLockApiError:
                errors["base"] = "cannot_connect"
            else:
                self._user_input = user_input
                if not self._locks:
                    errors["base"] = "no_locks"
                    return self.async_show_form(
                        step_id="user",
                        data_schema=_user_schema(user_input),
                        errors=errors,
                    )
                if len(self._locks) > 1:
                    return await self.async_step_lock()
                lock_id = str(self._locks[0]["lockId"])
                await self._async_set_lock_unique_id(lock_id)
                return self.async_create_entry(
                    title=self._entry_title(lock_id),
                    data={**user_input, CONF_LOCK_ID: lock_id},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_user_schema(user_input),
            errors=errors,
        )

    async def async_step_lock(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select lock when account has multiple locks."""
        errors: dict[str, str] = {}
        locks = {
            str(lock.get("lockId")): lock.get("lockName") or str(lock.get("lockId"))
            for lock in self._locks
            if lock.get("lockId") is not None
        }
        if user_input is not None:
            lock_id = user_input[CONF_LOCK_ID]
            await self._async_set_lock_unique_id(lock_id)
            return self.async_create_entry(
                title=self._entry_title(lock_id),
                data={**self._user_input, CONF_LOCK_ID: lock_id},
            )

        return self.async_show_form(
            step_id="lock",
            data_schema=vol.Schema({vol.Required(CONF_LOCK_ID): vol.In(locks)}),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start the re-authentication flow for an existing entry."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password and verify it against the cloud."""
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="reauth_failed")

        errors: dict[str, str] = {}
        if user_input is not None:
            api = DesmanLockApiClient(
                phone=entry.data[CONF_PHONE],
                password=user_input[CONF_PASSWORD],
                region_id=entry.data.get(CONF_REGION_ID, DEFAULT_REGION_ID),
            )
            try:
                await api.async_login()
            except DesmanLockAuthError:
                errors["base"] = "invalid_auth"
            except DesmanLockResponseError:
                errors["base"] = "cloud_rejected"
            except DesmanLockApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {vol.Required(CONF_PASSWORD): _password_selector()}
            ),
            description_placeholders={
                "phone": str(entry.data.get(CONF_PHONE, ""))
            },
            errors=errors,
        )

    async def _async_set_lock_unique_id(self, lock_id: str) -> None:
        """Set an ID that allows multiple locks from the same account."""
        await self.async_set_unique_id(f"{self._user_input[CONF_PHONE]}_{lock_id}")
        self._abort_if_unique_id_configured()

    def _entry_title(self, lock_id: str) -> str:
        """Return entry title."""
        for lock in self._locks:
            if str(lock.get("lockId")) == str(lock_id):
                return lock.get("lockName") or "Desman Lock"
        return "Desman Lock"

    @staticmethod
    @callback
    def async_get_options_flow(_config_entry: ConfigEntry) -> DesmanLockOptionsFlow:
        """Create the options flow."""
        return DesmanLockOptionsFlow()


class DesmanLockOptionsFlow(OptionsFlowWithReload):
    """Handle Desman Lock options.

    Credentials stay in ``entry.data``: the password field is only a
    "change password" input, left blank when the user tunes the polling
    interval or the unlock-state hold window. That keeps the plaintext
    password out of the options form payload.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage integration options."""
        errors: dict[str, str] = {}
        current_config = {**self.config_entry.data, **self.config_entry.options}

        if user_input is not None:
            new_password = str(user_input.pop(CONF_PASSWORD, "") or "").strip()
            user_input[CONF_SCAN_INTERVAL] = int(
                user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            )
            user_input[CONF_UNLOCK_HOLD_SECONDS] = int(
                user_input.get(
                    CONF_UNLOCK_HOLD_SECONDS, DEFAULT_UNLOCK_HOLD_SECONDS
                )
            )

            if new_password and new_password != current_config.get(CONF_PASSWORD):
                api = DesmanLockApiClient(
                    phone=current_config[CONF_PHONE],
                    password=new_password,
                    region_id=current_config.get(
                        CONF_REGION_ID, DEFAULT_REGION_ID
                    ),
                )
                try:
                    await api.async_login()
                except DesmanLockAuthError:
                    errors["base"] = "invalid_auth"
                except DesmanLockResponseError:
                    errors["base"] = "cloud_rejected"
                except DesmanLockApiError:
                    errors["base"] = "cannot_connect"
                else:
                    self.hass.config_entries.async_update_entry(
                        self.config_entry,
                        data={
                            **self.config_entry.data,
                            CONF_PASSWORD: new_password,
                        },
                    )
                    return self.async_create_entry(title="", data=user_input)
            else:
                return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(current_config),
            errors=errors,
        )


def _password_selector() -> selector.TextSelector:
    """Return a password selector."""
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )


def _scan_interval_validator() -> vol.All:
    """Return scan interval validator."""
    return vol.All(vol.Coerce(int), vol.Range(min=1))


def _unlock_hold_validator() -> vol.All:
    """Return unlock hold duration validator (0 disables optimistic state)."""
    return vol.All(vol.Coerce(int), vol.Range(min=0, max=600))


def _user_schema(user_input: dict[str, Any] | None = None) -> vol.Schema:
    """Return user step schema."""
    defaults = user_input or {}
    phone_key = (
        vol.Required(CONF_PHONE, default=defaults[CONF_PHONE])
        if CONF_PHONE in defaults
        else vol.Required(CONF_PHONE)
    )
    return vol.Schema(
        {
            phone_key: str,
            vol.Required(CONF_PASSWORD): _password_selector(),
            vol.Optional(
                CONF_REGION_ID,
                default=defaults.get(CONF_REGION_ID, DEFAULT_REGION_ID),
            ): str,
            vol.Optional(
                CONF_SCAN_INTERVAL,
                default=defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): _scan_interval_validator(),
            vol.Optional(
                CONF_UNLOCK_HOLD_SECONDS,
                default=defaults.get(
                    CONF_UNLOCK_HOLD_SECONDS, DEFAULT_UNLOCK_HOLD_SECONDS
                ),
            ): _unlock_hold_validator(),
        }
    )


def _options_schema(config: dict[str, Any]) -> vol.Schema:
    """Return options schema.

    The password field intentionally has no default so the current password
    is never sent back to the browser; an empty value means "keep it".
    """
    return vol.Schema(
        {
            vol.Optional(CONF_PASSWORD, default=""): _password_selector(),
            vol.Optional(
                CONF_SCAN_INTERVAL,
                default=config.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ): _scan_interval_validator(),
            vol.Optional(
                CONF_UNLOCK_HOLD_SECONDS,
                default=config.get(
                    CONF_UNLOCK_HOLD_SECONDS, DEFAULT_UNLOCK_HOLD_SECONDS
                ),
            ): _unlock_hold_validator(),
        }
    )