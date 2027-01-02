"""Actions that don't fit the lawn mower entity."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MowbiteConfigEntry
from .app import AppRefused, AppStatus
from .const import DOMAIN
from .entity import MowbiteEntity, async_add_when_there
from .events import Texts
from .features import ACTION, APP, RPC, STOP
from .mower import (
    ACTION_RESET_EMERGENCY,
    ACTION_RESET_JOB,
    ACTION_SKIP_AREA,
    ACTION_SKIP_PATH,
    ACTION_START,
    KEY_ACTIONS,
    KEY_STATE,
    KEY_STOP,
    CannotConnect,
    NotConfirmed,
    RpcError,
)
from .planning import ANGLE_RESET, KEY_PLANNING, LEFTOVERS
from .snooze import next_morning

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class MowbiteButtonDescription(ButtonEntityDescription):
    action_id: str


BUTTONS = (
    MowbiteButtonDescription(key="skip_area", translation_key="skip_area", action_id=ACTION_SKIP_AREA),
    # off until someone turns it on: an emergency stop has a reason out there at the mower, clearing it from afar
    # should be a choice
    MowbiteButtonDescription(
        key="reset_emergency",
        translation_key="reset_emergency",
        action_id=ACTION_RESET_EMERGENCY,
        entity_registry_enabled_default=False,
    ),
)


# only on mowers whose OpenMower has them
NEWER_BUTTONS = (
    MowbiteButtonDescription(key="skip_path", translation_key="skip_path", action_id=ACTION_SKIP_PATH),
    MowbiteButtonDescription(key="reset_job", translation_key="reset_job", action_id=ACTION_RESET_JOB),
)


@dataclass(frozen=True, kw_only=True)
class MowbiteSnoozeButtonDescription(ButtonEntityDescription):
    until_fn: Callable[[], datetime]


SNOOZE_BUTTONS = (
    MowbiteSnoozeButtonDescription(
        key="snooze_hour",
        translation_key="snooze_hour",
        entity_category=EntityCategory.CONFIG,
        until_fn=lambda: dt_util.utcnow() + timedelta(hours=1),
    ),
    MowbiteSnoozeButtonDescription(
        key="snooze_morning",
        translation_key="snooze_morning",
        entity_category=EntityCategory.CONFIG,
        until_fn=next_morning,
    ),
)


@dataclass(frozen=True, kw_only=True)
class MowbiteAppButtonDescription(ButtonEntityDescription):
    """What's done in the app with it, off at first like everything that changes something there."""

    press_fn: Callable[[AppStatus], Any]
    feature: str
    entity_registry_enabled_default: bool = False


def _pause_today(schedule: dict[str, Any]) -> dict[str, str | None]:
    """The schedule's pause line for not mowing today, from the schedule as the app has it now."""
    today = dt_util.now().date().isoformat()
    pause = schedule.get("pause")
    if pause and pause["until"] >= today:
        # a pause of all of it through today already is enough
        if pause["areas"] == "all":
            return {}
        # there's one pause line: a pause of some areas beyond today would be gone tomorrow
        if pause["until"] > today:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="longer_pause")
    return {"pause": f"{today} all"}


APP_BUTTONS = (
    MowbiteAppButtonDescription(
        key="blade_done",
        translation_key="blade_done",
        press_fn=lambda status: status.async_part_done("blade"),
        feature=APP + "maint_blade",
    ),
    MowbiteAppButtonDescription(
        key="cleaning_done",
        translation_key="cleaning_done",
        press_fn=lambda status: status.async_part_done("clean"),
        feature=APP + "maint_clean",
    ),
    MowbiteAppButtonDescription(
        key="skip_today",
        translation_key="skip_today",
        press_fn=lambda status: status.async_schedule_change(_pause_today),
        feature=APP + "schedule",
    ),
    MowbiteAppButtonDescription(
        key="end_pause",
        translation_key="end_pause",
        press_fn=lambda status: status.async_schedule_set({"pause": None}),
        feature=APP + "schedule",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MowbiteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(
        [
            *(MowbiteButton(entry, description) for description in BUTTONS),
            *(MowbiteSnoozeButton(entry, description) for description in SNOOZE_BUTTONS),
        ]
    )
    async_add_when_there(
        entry,
        async_add_entities,
        [
            *(
                (ACTION + description.action_id, lambda description=description: MowbiteButton(entry, description))
                for description in NEWER_BUTTONS
            ),
            (STOP, lambda: MowbiteEmergencyStopButton(entry)),
            (RPC + LEFTOVERS, lambda: MowbiteLeftoversButton(entry)),
            (RPC + ANGLE_RESET, lambda: MowbiteAngleResetButton(entry)),
            *(
                (description.feature, lambda description=description: MowbiteAppButton(entry, description))
                for description in APP_BUTTONS
            ),
        ],
    )


class MowbiteButton(MowbiteEntity, ButtonEntity):
    """A button for one mower_logic action, only there while the mower takes it."""

    entity_description: MowbiteButtonDescription
    _listen = (KEY_STATE, KEY_ACTIONS)

    def __init__(self, entry: MowbiteConfigEntry, description: MowbiteButtonDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.mower.action_enabled(self.entity_description.action_id) is not False

    async def async_press(self) -> None:
        if refused := self.mower.refusal(self.entity_description.action_id):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=refused)
        try:
            await self.mower.async_action(self.entity_description.action_id)
        except CannotConnect as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key) from err


class MowbiteEmergencyStopButton(MowbiteEntity, ButtonEntity):
    """Stops the mower like STOP at the mower, also while it doesn't let Home Assistant in. Never behind pause or go
    home: a mower it stopped stays so until its emergency stop is reset"""

    _attr_translation_key = "emergency_stop"
    _listen = (KEY_STOP,)

    def __init__(self, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, "emergency_stop")
        self._features = entry.runtime_data.features
        self._entry = entry

    @property
    def available(self) -> bool:
        # forgotten once the mower runs OpenMower again
        return self._features.has(STOP) and self.mower.can_emergency_stop

    async def async_press(self) -> None:
        try:
            held = await self.mower.async_emergency_stop()
        except NotConfirmed as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="stop_not_confirmed") from err
        notification_id = f"{DOMAIN}_stop_at_rest_{self.unique_id}"
        if held:
            persistent_notification.async_dismiss(self.hass, notification_id)
            return
        # no error, an automation goes on. but whoever wants to work at the mower has to know
        texts = Texts(self.hass.config.language)
        persistent_notification.async_create(
            self.hass, texts("stop_at_rest"), title=self._entry.title, notification_id=notification_id
        )


class MowbiteSnoozeButton(MowbiteEntity, ButtonEntity):
    """Pauses the notifications for a while."""

    entity_description: MowbiteSnoozeButtonDescription
    _listen = ()

    def __init__(self, entry: MowbiteConfigEntry, description: MowbiteSnoozeButtonDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        self.snooze.snooze_until(self.entity_description.until_fn())


class MowbiteLeftoversButton(MowbiteEntity, ButtonEntity):
    """Mows what the last job left: the planner gets the leftovers ready, then the mower starts. Only there while
    the mower is idle and there are leftovers to mow"""

    _attr_translation_key = "mow_leftovers"
    _listen = (KEY_STATE, KEY_ACTIONS, KEY_PLANNING)

    def __init__(self, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, "mow_leftovers")
        self._planning = entry.runtime_data.planning

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.mower.action_enabled(ACTION_START) is True
            and bool(self._planning.leftover_paths)
        )

    async def async_press(self) -> None:
        # asked before the leftovers are got ready: left ready without a start, the next start would mow only them
        if refused := self.mower.refusal(ACTION_START):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=refused)
        try:
            refused = await self._planning.async_mow_leftovers()
        except CannotConnect as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key) from err
        except (RpcError, TimeoutError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="planner_failed") from err
        if refused:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=refused)


class MowbiteAngleResetButton(MowbiteEntity, ButtonEntity):
    """The planner turns the lanes a little each mow (angle increment), this starts it again at its first angle."""

    _attr_translation_key = "reset_angle"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: MowbiteConfigEntry) -> None:
        super().__init__(entry, "reset_angle")
        self._planning = entry.runtime_data.planning

    async def async_press(self) -> None:
        if (self.mower.state or {}).get("current_state") not in (None, "IDLE"):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="only_idle")
        try:
            await self._planning.async_reset_angle()
        except CannotConnect as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key) from err
        except (RpcError, TimeoutError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="planner_failed") from err


class MowbiteAppButton(MowbiteEntity, ButtonEntity):
    """Something done in the MowBite app, without the mower."""

    entity_description: MowbiteAppButtonDescription
    _listen = ()

    def __init__(self, entry: MowbiteConfigEntry, description: MowbiteAppButtonDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self._status = entry.runtime_data.status

    @property
    def available(self) -> bool:
        return self._status.has(self.entity_description.feature.removeprefix(APP))

    async def async_press(self) -> None:
        try:
            await self.entity_description.press_fn(self._status)
        except AppRefused as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="app_refused") from err

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._status.add_listener(self.async_write_ha_state))
