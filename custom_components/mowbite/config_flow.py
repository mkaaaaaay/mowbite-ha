"""Setting up a mower: where its MQTT broker is."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .app import CannotReachApp, async_fetch
from .const import (
    CONF_APP_URL,
    CONF_DOOR,
    CONF_MAP,
    CONF_MOWER,
    CONF_PREFIX,
    CONF_SIZES,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
    MAP_MODES,
    MAX_BLADE,
    MOWER_LABELS,
    MOWER_MODELS,
    SIZE_KEYS,
)
from .door import ACCOUNT, Door, NotTheMower, WrongKey
from .mower import (
    DOOR_GONE,
    DOOR_KEY,
    CannotConnect,
    InvalidAuth,
    NoMower,
    async_find_door,
    async_probe,
    normalize_prefix,
)

_LOGGER = logging.getLogger(__name__)


def _login(defaults: Mapping[str, Any]) -> dict[vol.Marker, Any]:
    return {
        vol.Optional(CONF_USERNAME, description={"suggested_value": defaults.get(CONF_USERNAME)}): TextSelector(),
        vol.Optional(CONF_PASSWORD, description={"suggested_value": defaults.get(CONF_PASSWORD)}): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }


def _schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, vol.UNDEFINED)): TextSelector(),
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                NumberSelector(NumberSelectorConfig(min=1, max=65535, mode=NumberSelectorMode.BOX)),
                vol.Coerce(int),
            ),
            **_login(defaults),
            vol.Optional(CONF_PREFIX, description={"suggested_value": defaults.get(CONF_PREFIX)}): TextSelector(),
        }
    )


def _unique_id(data: dict[str, Any]) -> str:
    # one broker can carry several mowers behind different prefixes
    return f"{data[CONF_HOST].strip().lower()}:{data[CONF_PORT]}/{normalize_prefix(data.get(CONF_PREFIX))}"


async def _addresses(hass: HomeAssistant, host: str, port: int) -> set[str]:
    """The addresses a broker's name stands for, none when it can't be looked up."""
    try:
        async with asyncio.timeout(5):
            found = await hass.loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, TimeoutError):
        return set()
    return {info[4][0] for info in found}


async def _set_up_already(hass: HomeAssistant, data: dict[str, Any], but: str | None = None) -> bool:
    """Whether this mower is set up under another name of its broker (its IP here, its host name there): the same
    port and prefix at the same address. The mower has no id of its own to go by. but: the entry being moved"""
    others = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != but
        and entry.data.get(CONF_PORT) == data[CONF_PORT]
        and normalize_prefix(entry.data.get(CONF_PREFIX)) == normalize_prefix(data.get(CONF_PREFIX))
    ]
    if not others:
        return False
    mine = await _addresses(hass, data[CONF_HOST], data[CONF_PORT])
    for entry in others:
        if mine & await _addresses(hass, entry.data[CONF_HOST], entry.data[CONF_PORT]):
            return True
    return False


class MowbiteConfigFlow(ConfigFlow, domain=DOMAIN):
    """Asks for the broker and checks that a mower answers there."""

    VERSION = 1

    # what was entered when the user heard that it would go out unencrypted, entered once more they agree
    _warned: tuple[Any, ...] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MowbiteOptionsFlow:
        return MowbiteOptionsFlow()

    async def _check(
        self, data: dict[str, Any], entry: ConfigEntry | None = None, agreed: bool = False
    ) -> dict[str, str]:
        """Whether the mower lets it in with data, which gets the mower's encrypted door when it has one. entry: the
        one being changed, a login that came by the door once goes nowhere else. agreed: the user knows that the
        mower has no door anymore."""
        data.pop(CONF_DOOR, None)
        username, password = data.get(CONF_USERNAME), data.get(CONF_PASSWORD)
        if username and password and ACCOUNT.fullmatch(name := username.strip().lower()):
            # copied from the app with a space, say: the door is only looked for with the right name
            username, password = name, password.strip()
            data.update({CONF_USERNAME: username, CONF_PASSWORD: password})
        account = bool(username) and ACCOUNT.fullmatch(username) is not None
        # once encrypted it goes back to unencrypted only when the mower says it has no door anymore
        was_encrypted = entry is not None and entry.data.get(CONF_DOOR) is not None
        if was_encrypted and username and not account:
            if self.source == SOURCE_REAUTH:
                return {"base": "no_access"}
            # another broker's own login, or a mistyped access that would go out unencrypted
            if not self._agree(data):
                return {"base": "other_login"}
        where = data[CONF_HOST].strip(), data[CONF_PORT]
        prefix = data.get(CONF_PREFIX, "")
        same = entry is not None and (username, password) == (
            entry.data.get(CONF_USERNAME),
            entry.data.get(CONF_PASSWORD),
        )
        kept = entry.data.get(CONF_DOOR) if entry is not None and same and username else None
        try:
            if (door := Door.read(kept)) is not None:
                data[CONF_DOOR] = kept
                try:
                    await async_probe(*where, username, password, prefix, door=door)
                except WrongKey:
                    return {"base": "old_login"}
                except CannotConnect:
                    return {"base": "not_encrypted"}
                return {}
            if account and password:
                try:
                    door = await async_find_door(*where, username, [password], prefix)
                except CannotConnect:
                    if was_encrypted:
                        raise
                    door = None
                if door is not None:
                    # nobody knows where the key went before, it's renewed later
                    data[CONF_DOOR] = {"port": door.port, "pin": door.pin, "renewed": False}
                    try:
                        await async_probe(*where, username, password, prefix, door=door)
                    except CannotConnect:
                        if was_encrypted:
                            return {"base": "not_encrypted"}
                        # behind a firewall, say: as before, the entry tries again and tells
                        del data[CONF_DOOR]
                    else:
                        return {}
                elif was_encrypted and not agreed and not self._agree(data):
                    return {"base": "no_door"}
            await async_probe(*where, username, password, prefix)
        except (NotTheMower, InvalidAuth):
            return {"base": "invalid_access" if account else "invalid_auth"}
        except CannotConnect:
            return {"base": "cannot_connect"}
        except WrongKey:
            return {"base": "wrong_key"}
        except NoMower:
            return {"base": "no_mower"}
        except Exception:
            _LOGGER.exception("Unexpected error while checking the mower")
            return {"base": "unknown"}
        return {}

    def _agree(self, data: dict[str, Any]) -> bool:
        """Whether just this was entered before, and with it the user heard that it goes out unencrypted."""
        entered = tuple(data.get(key) for key in (CONF_HOST, CONF_PORT, CONF_PREFIX, CONF_USERNAME, CONF_PASSWORD))
        agreed = self._warned == entered
        self._warned = entered
        return agreed

    @staticmethod
    def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
        data = {**user_input, CONF_HOST: user_input[CONF_HOST].strip()}
        data[CONF_PREFIX] = normalize_prefix(user_input.get(CONF_PREFIX))
        return data

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = self._clean(user_input)
            await self.async_set_unique_id(_unique_id(data))
            self._abort_if_unique_id_configured()
            if await _set_up_already(self.hass, data):
                return self.async_abort(reason="already_configured")
            errors = await self._check(data)
            if not errors:
                # a second mower is told from the first by its broker, notifications are titled with it
                first = not self.hass.config_entries.async_entries(DOMAIN)
                title = DEFAULT_NAME if first else f"{DEFAULT_NAME} ({data[CONF_HOST]})"
                return self.async_create_entry(title=title, data=data)
        return self.async_show_form(step_id="user", data_schema=_schema(user_input or {}), errors=errors)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = self._clean(user_input)
            # moving to another broker is what this is for, only not onto a mower that's already set up
            other = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, _unique_id(data))
            if other is not None and other.entry_id != entry.entry_id:
                return self.async_abort(reason="already_configured")
            if await _set_up_already(self.hass, data, entry.entry_id):
                return self.async_abort(reason="already_configured")
            errors = await self._check(data, entry)
            if not errors:
                return self.async_update_reload_and_abort(entry, unique_id=_unique_id(data), data=data)
        return self.async_show_form(
            step_id="reconfigure", data_schema=_schema(user_input or dict(entry.data)), errors=errors
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        data = getattr(self._get_reauth_entry(), "runtime_data", None)
        trouble = data.mower.door_trouble if data is not None else None
        if trouble == DOOR_KEY:
            return await self.async_step_reauth_new_key()
        if trouble == DOOR_GONE:
            return await self.async_step_reauth_not_encrypted()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_new_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The encrypted connection ends at another key than the mower's."""
        return await self._async_login("reauth_new_key", user_input)

    async def async_step_reauth_not_encrypted(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The mower has no encrypted connection anymore: only the user goes back to one without."""
        return await self._async_login("reauth_not_encrypted", user_input)

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The login Home Assistant has at the mower, asked for when the mower doesn't let it in."""
        return await self._async_login("reauth_confirm", user_input)

    async def _async_login(self, step_id: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            # both left empty: the mower's login is off again
            data = {key: value for key, value in entry.data.items() if key not in (CONF_USERNAME, CONF_PASSWORD)}
            data.update({key: value for key, value in user_input.items() if value})
            errors = await self._check(data, entry, agreed=step_id == "reauth_not_encrypted")
            # let in is what was asked for, a mower that's quiet right now is taken up once it talks
            if not errors or errors == {"base": "no_mower"}:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(_login(user_input or {CONF_USERNAME: entry.data.get(CONF_USERNAME)})),
            errors=errors,
            description_placeholders={"name": entry.title},
        )


class MowbiteOptionsFlow(OptionsFlowWithReload):
    """Where the MowBite app runs, when the cards show the map, and the mower's sizes for drawing it."""

    def __init__(self) -> None:
        self._options: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = (user_input.get(CONF_APP_URL) or "").strip().rstrip("/")
            if url and "://" not in url:
                url = f"http://{url}"
            if url:
                try:
                    await async_fetch(self.hass, url)
                except CannotReachApp:
                    errors["base"] = "cannot_reach_app"
            if not errors:
                mower = user_input.get(CONF_MOWER, "none")
                self._options = {CONF_APP_URL: url, CONF_MAP: user_input.get(CONF_MAP, "app"), CONF_MOWER: mower}
                if mower == "custom":
                    return await self.async_step_sizes()
                self._options[CONF_SIZES] = MOWER_MODELS.get(mower)
                return self.async_create_entry(data=self._options)
        current = user_input or self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_APP_URL, description={"suggested_value": current.get(CONF_APP_URL)}): TextSelector(),
                    vol.Optional(CONF_MAP, default=current.get(CONF_MAP, "app")): SelectSelector(
                        SelectSelectorConfig(options=MAP_MODES, mode=SelectSelectorMode.DROPDOWN, translation_key="map_mode")
                    ),
                    vol.Optional(CONF_MOWER, default=current.get(CONF_MOWER, "none")): SelectSelector(
                        SelectSelectorConfig(
                            # the models by the names MowBite's table has for them, the two others translated
                            options=[
                                SelectOptionDict(value="none", label="none"),
                                *(SelectOptionDict(value=key, label=label) for key, label in MOWER_LABELS.items()),
                                SelectOptionDict(value="custom", label="custom"),
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="mower",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_sizes(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The mower's own sizes in cm, like under Mower sizes in the MowBite app, kept in metres like the app keeps them."""
        errors: dict[str, str] = {}
        if user_input is not None and SIZE_KEYS[0] in user_input:
            sizes = {key: round(float(user_input.get(key, 0)) / 100, 4) for key in SIZE_KEYS}
            if sizes["width"] <= 0 or sizes["front"] + sizes["rear"] <= 0:
                errors["base"] = "body_needed"
            elif not 0 <= sizes["blade"] <= MAX_BLADE:
                errors["blade"] = "blade_too_big"
            else:
                self._options[CONF_SIZES] = sizes
                return self.async_create_entry(data=self._options)
            current = user_input
        else:
            stored = self.config_entry.options.get(CONF_SIZES) or MOWER_MODELS["yf_nx"]
            current = {key: round(stored.get(key, 0) * 100, 1) for key in SIZE_KEYS}

        def cm(low: float, high: float) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(min=low, max=high, step=0.1, mode=NumberSelectorMode.BOX, unit_of_measurement="cm")
            )

        limits = {
            "width": cm(1, 200),
            "front": cm(-100, 200),
            "rear": cm(-100, 200),
            "blade": cm(0, MAX_BLADE * 100),
            "bladeAhead": cm(-100, 200),
            "bladeOffset": cm(-100, 100),
        }
        return self.async_show_form(
            step_id="sizes",
            data_schema=vol.Schema(
                {vol.Required(key, default=current.get(key, 0.0)): limits[key] for key in SIZE_KEYS}
            ),
            errors=errors,
        )
