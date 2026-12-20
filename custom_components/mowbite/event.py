"""The mower's events: what automations and notifications start from."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import MowbiteConfigEntry
from .entity import MowbiteEntity
from .events import EVENT_TYPES, SEVERITY_ERROR, EventReader, Texts
from .snooze import ACTION_SNOOZE_HOUR, ACTION_SNOOZE_MORNING

PARALLEL_UPDATES = 0

# events held back for a few seconds, to see what follows them (the same as the MowBite app's notifications):
# - sending the mower home while it mows makes mower_logic publish NAVIGATION_ERROR right before STATE DOCKING
#   (MowingBehavior only leaves it out for a pause, not for an abort), a real one isn't followed by the way home
# - a mow motor that doesn't start puts the mower into an emergency stop right after, that's one message: the
#   emergency stop with the motor as its reason
# - an emergency stop counts once it holds this long, one that's gone again before (a bump while leaving the dock)
#   is no message at all, and no "cleared" either
HOLD = {"navigation_error": 3, "mow_motor_spinup_failed": 15, "emergency": 10}
# events waiting for the mower to be back, the newest kept
WAITING = 20
# the state is the time of the last event to the millisecond: one in the same millisecond waits this long (s)
SAME_TIME = 0.002


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MowbiteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([MowbiteEvent(entry)])


class MowbiteEvent(MowbiteEntity, EventEntity):
    """Fires once for each of the mower's events: what OpenMower sends on events/json, and emergency stops."""

    _attr_translation_key = "events"
    _attr_event_types = EVENT_TYPES

    def __init__(self, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, "events")
        self._entry_id = entry.entry_id
        self._reader = EventReader()
        self._held: dict[str, CALLBACK_TYPE] = {}
        # due, not shown yet: while the mower is gone, or within the millisecond of the last one
        self._waiting: list[tuple[str, dict[str, Any]]] = []
        self._later: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        # events can come before the first robot_state (BOOTED right after connecting), they'd be lost otherwise
        return self.mower.connected

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.mower.add_event_listener(self._event))
        self.async_on_remove(self._drop_all)
        # an emergency stop that was on before this listened: nobody was told
        if self.mower.emergency_event is not None:
            self._event(self.mower.emergency_event)

    @callback
    def _event(self, event: dict[str, Any]) -> None:
        if event.get("type") == "STATE" and event.get("state") == "DOCKING":
            self._drop("navigation_error")
        # the message in the language Home Assistant is set to, for notifications that just pass it on
        texts = Texts(self.hass.config.language)
        fallback = (self.mower.state or {}).get("current_state")
        fired = self._reader.read(event, texts, fallback)
        if fired is None:
            return
        event_type, attributes = fired
        if event_type == "emergency" and "mow_motor_spinup_failed" in self._held:
            self._drop("mow_motor_spinup_failed")
            attributes.update(reason="mow_motor_spinup_failed", message=texts("emergency_spinup"))
        if event_type == "emergency_cleared" and "emergency" in self._held:
            self._drop("emergency")
            return
        # whether notifications are paused, and the buttons a notification can offer to pause them (the app
        # fires mobile_app_notification_action with that action when one is pressed). a pause for a while is for a
        # job's news, a problem still gets through: the buttons are on every message, one tap on "docked" would hide
        # an emergency stop until the morning. a theft alarm isn't a job's news either. switched off, nothing goes out
        # urgent: through a snooze, and pushed as time-sensitive by the blueprint
        urgent = attributes["severity"] == SEVERITY_ERROR or event_type == "alarm"
        attributes["urgent"] = urgent
        attributes["snoozed"] = self.snooze.off or (self.snooze.until is not None and not urgent)
        attributes["notification_actions"] = [
            {"action": ACTION_SNOOZE_HOUR + self._entry_id, "title": texts("snooze_hour")},
            {"action": ACTION_SNOOZE_MORNING + self._entry_id, "title": texts("snooze_morning")},
        ]
        if event_type in HOLD:
            self._hold(event_type, attributes)
        else:
            self._fire(event_type, attributes)

    @callback
    def _hold(self, event_type: str, attributes: dict[str, Any]) -> None:
        self._drop(event_type)

        @callback
        def fire(_now: Any) -> None:
            self._held.pop(event_type, None)
            self._fire(event_type, attributes)

        self._held[event_type] = async_call_later(self.hass, HOLD[event_type], fire)

    @callback
    def _drop(self, event_type: str) -> None:
        if cancel := self._held.pop(event_type, None):
            cancel()

    @callback
    def _drop_all(self) -> None:
        for event_type in list(self._held):
            self._drop(event_type)
        self._waiting.clear()
        if self._later is not None:
            self._later()
            self._later = None

    @callback
    def _update(self) -> None:
        super()._update()
        self._show()

    @callback
    def _fire(self, event_type: str, attributes: dict[str, Any]) -> None:
        self._waiting.append((event_type, attributes))
        del self._waiting[:-WAITING]
        self._show()

    @callback
    def _show(self, _now: Any = None) -> None:
        """The events waiting, in order, each as a change of the state from one time to another: a trigger on the
        state (the blueprint) sees nothing out of unavailable, nor between two equal times."""
        if _now is not None:
            self._later = None
        while self._waiting and self._later is None and self.available:
            shown = self.hass.states.get(self.entity_id)
            if shown is not None and shown.state == STATE_UNAVAILABLE:
                # back first, the event after it
                self.async_write_ha_state()
                if (shown := self.hass.states.get(self.entity_id)) is None or shown.state == STATE_UNAVAILABLE:
                    return
            if shown is not None and shown.state == dt_util.utcnow().isoformat(timespec="milliseconds"):
                self._later = async_call_later(self.hass, SAME_TIME, self._show)
                return
            event_type, attributes = self._waiting.pop(0)
            self._trigger_event(event_type, attributes)
            self.async_write_ha_state()
