"""What the mower and the app can do, so an entity only comes once there's something behind it."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN

STORAGE_VERSION = 1

# what a feature is called: an rpc the mower answers, an action it lists, an endpoint of the app
RPC = "rpc:"
ACTION = "action:"
APP = "app:"
# a sensor the mower lists in sensor_infos/json
SENSOR = "sensor:"
# events/json came (any OpenMower that records events)
EVENTS = "events"
# map/json came with an area to mow
MAP = "map"
# the gps datum came (params/json): the map has a place on earth
DATUM = "datum"
# MowBite OS takes an emergency stop without a login
STOP = "stop"


class Features:
    """The features seen so far, kept over restarts: a mower that's off in winter keeps its entities."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[list[str]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.features")
        self._have: set[str] = set()
        self._unsaved = False
        self._listeners: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        if isinstance(stored, list):
            self._have = {feature for feature in stored if isinstance(feature, str)}

    @property
    def seen(self) -> list[str]:
        """Every feature seen so far."""
        return sorted(self._have)

    def has(self, need: str | Iterable[str]) -> bool:
        """One feature, or any of several."""
        if isinstance(need, str):
            return need in self._have
        return any(feature in self._have for feature in need)

    @callback
    def add(self, features: Iterable[str]) -> None:
        new = set(features) - self._have
        if not new:
            return
        self._have |= new
        self._unsaved = True
        self._store.async_delay_save(self._saved, 5)
        for listener in list(self._listeners):
            listener()

    @callback
    def keep_rpcs(self, methods: Iterable[str]) -> None:
        """Of the rpcs only these, for a mower that runs OpenMower again. It takes no emergency stop either."""
        kept = {RPC + method for method in methods}
        gone = {feature for feature in self._have if (feature.startswith(RPC) and feature not in kept) or feature == STOP}
        if not gone:
            return
        self._have -= gone
        self._unsaved = True
        self._store.async_delay_save(self._saved, 5)

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _saved(self) -> list[str]:
        self._unsaved = False
        return sorted(self._have)

    async def async_flush(self) -> None:
        """Saves now what waits to be saved, nothing is written later."""
        if self._unsaved:
            await self._store.async_save(self._saved())

    async def async_remove(self) -> None:
        await self._store.async_remove()
