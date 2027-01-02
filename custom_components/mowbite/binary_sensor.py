"""Yes/no from robot_state: emergency, charging, rain. MowBite OS's theft alarm."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MowbiteConfigEntry
from .app import AppStatus, part_hours_left
from .asked import Asked
from .entity import MowbiteEntity, async_add_when_there
from .features import APP, RPC
from .mower import finite_number

PARALLEL_UPDATES = 0

ALARM_GET = "alarm.get"
KEY_ALARM = "alarm"
ALARMS = ("moved", "taken")


@dataclass(frozen=True, kw_only=True)
class MowbiteBinarySensorDescription(BinarySensorEntityDescription):
    state_key: str = ""
    # worked out from robot_state instead of one of its flags
    value_fn: Callable[[dict], bool | None] | None = None


def _gps_fix(state: dict) -> bool | None:
    pose = state.get("pose")
    accuracy = finite_number(pose.get("pos_accuracy")) if isinstance(pose, dict) else None
    # 999 and more is no fix at all: the gps is off while the mower stands, or it lost it
    return accuracy < 999 if accuracy is not None else None


BINARY_SENSORS = (
    MowbiteBinarySensorDescription(
        key="emergency",
        translation_key="emergency",
        device_class=BinarySensorDeviceClass.PROBLEM,
        state_key="emergency",
    ),
    MowbiteBinarySensorDescription(
        key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        state_key="is_charging",
    ),
    MowbiteBinarySensorDescription(
        key="rain",
        translation_key="rain",
        device_class=BinarySensorDeviceClass.MOISTURE,
        state_key="rain_detected",
    ),
    MowbiteBinarySensorDescription(
        key="gps_fix",
        translation_key="gps_fix",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_gps_fix,
    ),
)


@dataclass(frozen=True, kw_only=True)
class MowbiteAppBinarySensorDescription(BinarySensorEntityDescription):
    """Yes/no from what the app tells."""

    value_fn: Callable[[AppStatus], bool | None]
    feature: str


def _due(part: str) -> Callable[[AppStatus], bool | None]:
    def value(status: AppStatus) -> bool | None:
        left = part_hours_left(status.stats, part)
        return None if left is None else left <= 0

    return value


# a part due for maintenance after as many blade hours as set in the app, off at first
APP_BINARY_SENSORS = (
    MowbiteAppBinarySensorDescription(
        key="blade_change_due",
        translation_key="blade_change_due",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_registry_enabled_default=False,
        value_fn=_due("blade"),
        feature=APP + "maint_blade",
    ),
    MowbiteAppBinarySensorDescription(
        key="cleaning_due",
        translation_key="cleaning_due",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_registry_enabled_default=False,
        value_fn=_due("clean"),
        feature=APP + "maint_clean",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MowbiteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(MowbiteBinarySensor(entry, description) for description in BINARY_SENSORS)
    async_add_when_there(
        entry,
        async_add_entities,
        [
            (APP + "schedule", lambda: MowbiteScheduleSensor(entry)),
            (RPC + ALARM_GET, lambda: MowbiteAlarmSensor(hass, entry)),
            *(
                (description.feature, lambda description=description: MowbiteAppBinarySensor(entry, description))
                for description in APP_BINARY_SENSORS
            ),
        ],
    )


class MowbiteBinarySensor(MowbiteEntity, BinarySensorEntity):
    """One flag from robot_state."""

    entity_description: MowbiteBinarySensorDescription

    def __init__(self, entry: MowbiteConfigEntry, description: MowbiteBinarySensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        if self.mower.state is None:
            return None
        if self.entity_description.value_fn:
            return self.entity_description.value_fn(self.mower.state)
        return bool(self.mower.state.get(self.entity_description.state_key))


class MowbiteScheduleSensor(MowbiteEntity, BinarySensorEntity):
    """Whether the app's schedule starts the mower, as the app has it (read only, the app is where it's set)."""

    _attr_translation_key = "schedule"
    _listen = ()

    def __init__(self, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, "schedule")
        self._status = entry.runtime_data.status

    @property
    def available(self) -> bool:
        return self._status.schedule is not None

    @property
    def is_on(self) -> bool | None:
        return None if self._status.schedule is None else self._status.schedule["enabled"]

    @property
    def extra_state_attributes(self) -> dict[str, int] | None:
        return None if self._status.schedule is None else {"plans": self._status.schedule["plans"]}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._status.add_listener(self.async_write_ha_state))


class MowbiteAppBinarySensor(MowbiteEntity, BinarySensorEntity):
    """Yes/no from the app's status, without the mower."""

    entity_description: MowbiteAppBinarySensorDescription
    _listen = ()

    def __init__(self, entry: MowbiteConfigEntry, description: MowbiteAppBinarySensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self._status = entry.runtime_data.status

    @property
    def available(self) -> bool:
        return self.is_on is not None

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self._status)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._status.add_listener(self.async_write_ha_state))


class MowbiteAlarmSensor(MowbiteEntity, BinarySensorEntity):
    """MowBite OS's theft alarm: on once the mower was moved or carried off from its dock, until it's cleared in the
    app. Asked each time the mower comes, so an alarm from while Home Assistant wasn't there isn't missed. The
    last answer stays while the mower is gone, a carried off one may not come back. Its position stays in the app"""

    _attr_translation_key = "alarm"
    _attr_device_class = BinarySensorDeviceClass.TAMPER
    _listen = (KEY_ALARM,)

    def __init__(self, hass: HomeAssistant, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, KEY_ALARM)
        self._alarm = Asked(hass, entry, ALARM_GET, KEY_ALARM, ("ALARM",), {}, self._told)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._alarm.start()

    @staticmethod
    def _told(event: dict[str, Any]) -> dict[str, Any] | None:
        """An alarm as its event tells it, like alarm.get would. One cleared is asked for."""
        if event.get("state") not in ALARMS:
            return None
        return {**{key: event.get(key) for key in ("state", "reason", "distance", "limit")}, "since": event.get("since")}

    @property
    def _answer(self) -> dict[str, Any] | None:
        answer = self._alarm.answer
        return answer if isinstance(answer, dict) and isinstance(answer.get("state"), str) else None

    @property
    def available(self) -> bool:
        return self._answer is not None

    @property
    def is_on(self) -> bool | None:
        return None if self._answer is None else self._answer["state"] in ALARMS

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        answer = self._answer
        if answer is None or answer["state"] not in ALARMS:
            return None
        since = finite_number(answer.get("since"))
        return {
            "alarm": answer["state"],
            "reason": answer.get("reason"),
            "since": dt_util.utc_from_timestamp(since).isoformat() if since is not None else None,
            "distance": finite_number(answer.get("distance")),
            "limit": finite_number(answer.get("limit")),
        }
