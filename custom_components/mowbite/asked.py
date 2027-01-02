"""What one of the mower's rpcs answers, kept and asked again whenever it may have changed."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant, callback

from . import MowbiteConfigEntry
from .features import RPC
from .mower import KEY_STATE

# while it never answered, it's asked again at most this often (s)
RETRY = 60


class Asked:
    """One rpc's answer, asked once the mower told what it offers, when it comes back, after the events that say it
    changed and every minute while it never answered. Listeners of key hear of each new answer."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MowbiteConfigEntry,
        method: str,
        key: str,
        events: tuple[str, ...],
        params: dict[str, Any] | None = None,
        told: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._mower = entry.runtime_data.mower
        self._features = entry.runtime_data.features
        self._method = method
        self._feature = RPC + method
        self._key = key
        self._events = events
        self._params = params
        # the answer one of its events gives by itself, None when it has to be asked
        self._told = told
        # the last answer, None before one came
        self.answer: Any = None
        # whether the last one asked for didn't come, what's there is from before then
        self._missed = False
        self._asking = False
        self._again = False
        self._asked_at = -RETRY
        self._was_available = False

    def start(self) -> None:
        for stop in (
            self._mower.add_listener(KEY_STATE, self._state),
            self._mower.add_event_listener(self._event),
            self._entry.runtime_data.planning.add_hello_listener(self.ask),
        ):
            self._entry.async_on_unload(stop)
        self._state()

    @callback
    def ask(self) -> None:
        self._asked_at = time.monotonic()
        if not self._features.has(self._feature):
            if self.answer is not None:
                # MowBite OS is gone from the mower, its last answer says nothing any more
                self.answer = None
                self._mower.notify(self._key)
            return
        if not self._mower.available:
            return
        if self._asking:
            # something changed while it was being asked: once more after this one
            self._again = True
            return
        self._asking = True
        self._entry.async_create_background_task(self._hass, self._async_ask(), f"mowbite {self._method}")

    async def _async_ask(self) -> None:
        try:
            answer = await self._mower.async_ask(self._method, self._params)
        finally:
            self._asking = False
        self._missed = answer is None
        if answer is not None:
            self.answer = answer
            self._mower.notify(self._key)
        if self._again:
            self._again = False
            self.ask()

    @callback
    def _state(self) -> None:
        available = self._mower.available
        came = available and not self._was_available
        self._was_available = available
        if came or ((self.answer is None or self._missed) and time.monotonic() - self._asked_at >= RETRY):
            self.ask()

    @callback
    def _event(self, event: dict[str, Any]) -> None:
        if event.get("type") in self._events:
            # the mower may be out of reach before it's asked
            if self._told is not None and (told := self._told(event)) is not None:
                self.answer = told
                self._mower.notify(self._key)
            self.ask()
