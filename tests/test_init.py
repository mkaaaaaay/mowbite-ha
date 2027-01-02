"""The entities once a mower is set up."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import persistent_notification
from homeassistant.components.lawn_mower import LawnMowerActivity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.mowbite import mower as mower_module
from custom_components.mowbite.event import SAME_TIME
from custom_components.mowbite.events import Texts
from custom_components.mowbite.mower import STALE_AFTER, Mower, NotConfirmed

from .conftest import ACTIONS, ROBOT_STATE, send

MOWER = "lawn_mower.openmower"


async def test_unknown_until_the_mower_speaks(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MOWER).state == STATE_UNKNOWN

    mower: Mower = entry.runtime_data.mower
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == LawnMowerActivity.DOCKED

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_states(hass: HomeAssistant, mower: Mower) -> None:
    assert hass.states.get("sensor.openmower_battery").state == "83"
    assert hass.states.get("sensor.openmower_state").state == "idle"
    assert hass.states.get("sensor.openmower_gps_quality").state == "97"
    assert hass.states.get("binary_sensor.openmower_charging").state == "on"
    assert hass.states.get("binary_sensor.openmower_emergency_stop").state == "off"
    assert hass.states.get("binary_sensor.openmower_rain").state == "off"
    # nothing on the sensor topic yet
    assert hass.states.get("sensor.openmower_battery_voltage").state == STATE_UNAVAILABLE
    send(mower, "sensors/om_v_battery/data", "28.41")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_battery_voltage").state == "28.41"


@pytest.mark.parametrize(
    ("changes", "activity"),
    [
        ({"current_state": "MOWING"}, LawnMowerActivity.MOWING),
        ({"current_state": "UNDOCKING"}, LawnMowerActivity.MOWING),
        ({"current_state": "PAUSED"}, LawnMowerActivity.PAUSED),
        ({"current_state": "DOCKING"}, LawnMowerActivity.RETURNING),
        ({"current_state": "MOWING", "emergency": 1}, LawnMowerActivity.ERROR),
    ],
)
async def test_activity(hass: HomeAssistant, mower: Mower, changes: dict, activity: LawnMowerActivity) -> None:
    send(mower, "robot_state/json", {**ROBOT_STATE, **changes})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == activity


async def test_idle_in_the_dock_or_on_the_lawn(hass: HomeAssistant, mower: Mower) -> None:
    # Home Assistant before 2026.10 only knows docked
    idle = getattr(LawnMowerActivity, "IDLE", LawnMowerActivity.DOCKED)
    # charging: in the dock
    assert hass.states.get(MOWER).state == LawnMowerActivity.DOCKED
    # not charging, nothing on the charging contacts: standing on the lawn
    send(mower, "robot_state/json", {**ROBOT_STATE, "is_charging": 0})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == idle
    # fully charged it doesn't charge, but the contacts still have the dock's voltage
    send(mower, "sensors/om_v_charge/data", "28.9")
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == LawnMowerActivity.DOCKED
    send(mower, "sensors/om_v_charge/data", "0.1")
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == idle


async def test_a_charge_voltage_that_stopped_coming_is_no_dock(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mower: Mower
) -> None:
    idle = getattr(LawnMowerActivity, "IDLE", LawnMowerActivity.DOCKED)
    send(mower, "robot_state/json", {**ROBOT_STATE, "is_charging": 0})
    send(mower, "sensors/om_v_charge/data", "28.9")
    send(mower, "sensors/om_v_battery/data", "27.2")
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == LawnMowerActivity.DOCKED
    assert hass.states.get("sensor.openmower_battery_voltage").state == "27.2"
    # robot_state goes on, the sensors don't: the last charge voltage isn't the dock any more
    freezer.tick(STALE_AFTER - 10)
    send(mower, "robot_state/json", {**ROBOT_STATE, "is_charging": 0})
    freezer.tick(11)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == idle
    assert hass.states.get("sensor.openmower_battery_voltage").state == STATE_UNAVAILABLE


async def _call(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call("lawn_mower", service, {ATTR_ENTITY_ID: MOWER}, blocking=True)


def _enable(mower: Mower, *action_ids: str) -> None:
    send(mower, "actions/json", [{**a, "enabled": int(a["action_id"] in action_ids)} for a in ACTIONS])


def _becomes(mower: Mower, current: str) -> Callable[[str], None]:
    """What the mower does with an action: robot_state shows that state."""
    return lambda _: send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": current})


async def test_start_pause_dock(hass: HomeAssistant, mower: Mower) -> None:
    with patch.object(mower, "async_action", AsyncMock()) as action:
        await _call(hass, "start_mowing")
        action.assert_awaited_once_with("mower_logic:idle/start_mowing")

        _enable(mower, "mower_logic:mowing/pause", "mower_logic:mowing/abort_mowing")
        send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING"})
        action.reset_mock()
        action.side_effect = _becomes(mower, "PAUSED")
        await _call(hass, "pause")
        action.assert_awaited_once_with("mower_logic:mowing/pause")

        _enable(mower, "mower_logic:mowing/continue", "mower_logic:mowing/abort_mowing")
        send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "PAUSED"})
        action.reset_mock()
        await _call(hass, "start_mowing")
        action.assert_awaited_once_with("mower_logic:mowing/continue")

        action.reset_mock()
        action.side_effect = _becomes(mower, "DOCKING")
        await _call(hass, "dock")
        action.assert_awaited_once_with("mower_logic:mowing/abort_mowing")


async def test_action_the_mower_doesnt_take(hass: HomeAssistant, mower: Mower) -> None:
    """A start it doesn't offer isn't sent. Stopping is, whatever the list says: it drops one it doesn't take."""
    with patch.object(mower, "async_action", AsyncMock()) as action:
        _enable(mower)
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, "start_mowing")
        assert err.value.translation_key == "action_unavailable"
        action.assert_not_awaited()
        action.side_effect = _becomes(mower, "IDLE")
        await _call(hass, "pause")
        action.assert_awaited_once_with("mower_logic:mowing/pause")


@pytest.mark.parametrize("service", ["pause", "dock"])
async def test_stop_while_it_leaves_the_dock(hass: HomeAssistant, mower: Mower, service: str) -> None:
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    with patch.object(mower, "async_action", AsyncMock(side_effect=_becomes(mower, "IDLE"))) as action:
        await _call(hass, service)
        action.assert_awaited_once_with("mower_logic:undocking/abort_undocking")


async def test_stop_the_mower_doesnt_follow(hass: HomeAssistant, mower: Mower) -> None:
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    with (
        patch.object(mower, "async_action", AsyncMock()),
        patch.object(mower_module, "STOP_ANSWER", 0.01),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _call(hass, "dock")
    assert err.value.translation_key == "not_stopped"


async def test_a_stop_without_the_pause(hass: HomeAssistant, mower: Mower) -> None:
    """OpenMower stopped but doesn't take its own pause: the action says that it may set off again."""
    mower.takes_pause = True
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    with (
        patch.object(mower, "async_action", AsyncMock(side_effect=_becomes(mower, "IDLE"))),
        patch.object(mower, "async_rpc", AsyncMock(side_effect=TimeoutError)),
        patch.object(mower_module, "STOP_ANSWER", 0.05),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _call(hass, "dock")
    assert err.value.translation_key == "not_held"
    mower.close()


async def test_no_start_with_the_emergency_stop_on(hass: HomeAssistant, mower: Mower) -> None:
    """The mower still offers start and continue then, an automation would send it off."""
    with patch.object(mower, "async_action", AsyncMock()) as action:
        send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, "start_mowing")
        assert err.value.translation_key == "emergency_active"
        _enable(mower, "mower_logic:mowing/continue", "mower_logic:mowing/abort_mowing")
        send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "PAUSED", "emergency": 1})
        with pytest.raises(HomeAssistantError) as err:
            await _call(hass, "start_mowing")
        assert err.value.translation_key == "emergency_active"
        action.assert_not_awaited()
        # home is still taken
        action.side_effect = _becomes(mower, "DOCKING")
        await _call(hass, "dock")
        action.assert_awaited_once_with("mower_logic:mowing/abort_mowing")


async def test_asks_for_a_login(hass: HomeAssistant, mower: Mower) -> None:
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "open"})
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()
    # the mower's login switched on: Home Assistant asks for one of its own
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert (flow["handler"], flow["context"]["source"], flow["step_id"]) == ("mowbite", "reauth", "reauth_confirm")
    # once, however often the mower says it
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "unset"})
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    await hass.async_block_till_done()
    assert len(hass.config_entries.flow.async_progress()) == 1


async def test_emergency_stop_button(hass: HomeAssistant, mower: Mower) -> None:
    stop = "button.openmower_stop_emergency_stop"
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "open"})
    await hass.async_block_till_done()
    assert hass.states.get(stop) is None
    # there also while the mower lets Home Assistant see nothing else
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "unset", "stop": True})
    mower._state_at = 0.0
    mower.check()
    await hass.async_block_till_done()
    assert hass.states.get("lawn_mower.openmower").state == STATE_UNKNOWN
    assert hass.states.get(stop).state != STATE_UNAVAILABLE
    with patch.object(mower, "async_emergency_stop", AsyncMock()) as sent:
        await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: stop}, blocking=True)
        sent.assert_awaited_once_with()
        sent.side_effect = NotConfirmed
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: stop}, blocking=True)
        assert err.value.translation_key == "stop_not_confirmed"
        # while Home Assistant connects anew a press goes out as well
        sent.reset_mock(side_effect=True)
        mower._connected = False
        mower._notify_all()
        await hass.async_block_till_done()
        await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: stop}, blocking=True)
        sent.assert_awaited_once_with()
    # gone only while the mower is there and says it takes none, a cleared status doesn't say so
    mower._connected = True
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "open"})
    await hass.async_block_till_done()
    assert hass.states.get(stop).state == STATE_UNAVAILABLE
    mower.handle("mowbite/auth/status", b"")
    await hass.async_block_till_done()
    assert hass.states.get(stop).state != STATE_UNAVAILABLE
    # pause and go home never use it
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING"})
    await hass.async_block_till_done()
    with (
        patch.object(mower, "async_emergency_stop", AsyncMock()) as sent,
        patch.object(mower, "async_stop", AsyncMock()) as stopped,
    ):
        for service in ("pause", "dock"):
            await _call(hass, service)
        assert stopped.await_count == 2
        sent.assert_not_awaited()


async def test_action_without_connection(hass: HomeAssistant, mower: Mower) -> None:
    mower._client = None
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "start_mowing")
    assert err.value.translation_key == "not_connected"


async def test_buttons(hass: HomeAssistant, entity_registry: er.EntityRegistry, mower: Mower) -> None:
    skip = "button.openmower_skip_area"
    assert hass.states.get(skip).state == STATE_UNAVAILABLE
    _enable(mower, "mower_logic:mowing/skip_area")
    await hass.async_block_till_done()
    assert hass.states.get(skip).state != STATE_UNAVAILABLE
    with patch.object(mower, "async_action", AsyncMock()) as action:
        await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: skip}, blocking=True)
        action.assert_awaited_once_with("mower_logic:mowing/skip_area")
    # clearing an emergency stop from afar is opt-in
    reset = entity_registry.async_get("button.openmower_reset_emergency_stop")
    assert reset.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_events(hass: HomeAssistant, mower: Mower) -> None:
    event = "event.openmower_events"
    assert hass.states.get(event).state == "unknown"
    send(mower, "events/json", {"id": "1", "type": "STATE", "state": "MOWING"})
    await hass.async_block_till_done()
    assert hass.states.get(event).state == "unknown"

    send(mower, "events/json", {"id": "2", "type": "DOCKING", "reason": "Rain detected"})
    await hass.async_block_till_done()
    state = hass.states.get(event)
    assert state.attributes["event_type"] == "heading_home"
    assert state.attributes["reason"] == "rain"
    assert state.attributes["severity"] == "info"
    assert state.attributes["message"] == "Heading home: rain"


def _fired(hass: HomeAssistant) -> list[str]:
    """The event types the event entity fires from now on."""
    fired: list[str] = []

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) and new.state not in ("unknown", STATE_UNAVAILABLE):
            fired.append(new.attributes["event_type"])

    async_track_state_change_event(hass, "event.openmower_events", changed)
    return fired


# what the simulator sent for start, pause, continue, home, two docking retries and docked
SIM_RUN = [
    {"type": "STATE", "state": "MOWING"},
    {"type": "AREA", "area_name": "Patch A"},
    {"type": "GPS", "available": True},
    {"type": "BLADES", "enabled": True},
    {"type": "BLADES", "enabled": False},
    {"type": "BLADES", "enabled": True},
    {"type": "NAVIGATION_ERROR"},
    {"type": "STATE", "state": "DOCKING"},
    {"type": "BLADES", "enabled": False},
    {"type": "GPS", "available": False},
    {"type": "DOCKING_RETRY", "reason": "dock_failed", "attempts": 1},
    {"type": "STATE", "state": "UNDOCKING"},
    {"type": "GPS", "available": True},
    {"type": "UNDOCKED"},
    {"type": "STATE", "state": "DOCKING"},
    {"type": "GPS", "available": False},
    {"type": "DOCKING_RETRY", "reason": "dock_failed", "attempts": 2},
    {"type": "STATE", "state": "UNDOCKING"},
    {"type": "GPS", "available": True},
    {"type": "UNDOCKED"},
    {"type": "STATE", "state": "DOCKING"},
    {"type": "DOCKED"},
    {"type": "STATE", "state": "IDLE"},
]


async def test_simulator_run(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    for i, event in enumerate(SIM_RUN):
        send(mower, "events/json", {"id": str(i), **event})
        await all_shown(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    # the NAVIGATION_ERROR was sending it home, the UNDOCKED backing out for another try
    assert fired == ["area_started", "docking_retry", "docking_retry", "docked"]


async def test_navigation_error_on_its_own(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", {"id": "1", "type": "STATE", "state": "MOWING"})
    send(mower, "events/json", {"id": "2", "type": "NAVIGATION_ERROR"})
    await hass.async_block_till_done()
    assert fired == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    assert fired == ["navigation_error"]
    assert hass.states.get("event.openmower_events").attributes["severity"] == "error"


async def test_emergency_stop(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    await hass.async_block_till_done()
    # it counts once it holds 10 s
    assert fired == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    state = hass.states.get("event.openmower_events")
    assert fired == ["emergency"]
    assert state.attributes["message"] == "Emergency stop"
    assert state.attributes["severity"] == "error"
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 0})
    await all_shown(hass)
    assert fired == ["emergency", "emergency_cleared"]


async def all_shown(hass: HomeAssistant) -> None:
    """Waits out the events in the same millisecond as the one before, they come a moment later."""
    await asyncio.sleep(SAME_TIME * 2)
    await hass.async_block_till_done()


def _changes(hass: HomeAssistant) -> list[tuple[str | None, str, str | None]]:
    """Each change of the event entity: the state before, the state after and its event type."""
    changes: list[tuple[str | None, str, str | None]] = []

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is not None:
            changes.append((old.state if old else None, new.state, new.attributes.get("event_type")))

    async_track_state_change_event(hass, "event.openmower_events", changed)
    return changes


async def test_a_held_emergency_stop_comes_once_the_mower_is_back(hass: HomeAssistant, mower: Mower) -> None:
    """Due while the mower was gone: told when it's back, as a change from a time to a time, not out of unavailable."""
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    await hass.async_block_till_done()
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    changes = _changes(hass)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert hass.states.get("event.openmower_events").state == STATE_UNAVAILABLE
    assert changes == []
    mower._connected = True
    mower._notify_all()
    await hass.async_block_till_done()
    told = [change for change in changes if change[2] == "emergency"]
    assert len(told) == 1
    assert told[0][0] not in (STATE_UNAVAILABLE, told[0][1])


async def test_two_events_in_one_millisecond_both_change_the_state(
    hass: HomeAssistant, mower: Mower, freezer: FrozenDateTimeFactory
) -> None:
    """A trigger on the state sees no change between two equal times: the second one comes a moment later."""
    changes = _changes(hass)
    send(mower, "events/json", {"id": "1", "type": "UNDOCKED"})
    send(mower, "events/json", {"id": "2", "type": "AREA", "area_name": "Front"})
    await hass.async_block_till_done()
    assert [change[2] for change in changes] == ["undocked"]
    freezer.tick(0.01)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [change[2] for change in changes] == ["undocked", "area_started"]
    assert all(old != new for old, new, _ in changes)


async def test_emergency_stop_with_its_reason(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    # mower_logic says why a moment later
    send(mower, "events/json", {"id": "1", "type": "EMERGENCY", "emergency": True, "reason": "4"})
    await hass.async_block_till_done()
    assert fired == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert fired == ["emergency"]
    state = hass.states.get("event.openmower_events")
    assert state.attributes["message"] == "Emergency stop: stop button"
    assert state.attributes["reason"] == 4
    assert hass.states.get("sensor.openmower_last_problem").state == "Emergency stop: stop button"


async def test_emergency_stop_on_before_home_assistant(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The stop was on when the first robot_state came, before the event entity listened: told once all the same."""

    async def run(self: Mower) -> None:
        self._connected = True
        send(self, "robot_state/json", {**ROBOT_STATE, "emergency": 1})

    fired = _fired(hass)
    with patch.object(Mower, "run", run):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data.mower.emergency_event is not None
    assert fired == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert fired == ["emergency"]


async def test_short_emergency_stop_is_no_message(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=4))
    await hass.async_block_till_done()
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 0})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    assert fired == []


async def test_mow_motor_spinup_is_the_emergency_reason(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", {"id": "1", "type": "STATE", "state": "MOWING"})
    send(mower, "events/json", {"id": "2", "type": "MOW_MOTOR_SPINUP_FAILED"})
    await hass.async_block_till_done()
    assert fired == []
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING", "emergency": 1})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
    await hass.async_block_till_done()
    # one message, not two
    assert fired == ["emergency"]
    state = hass.states.get("event.openmower_events")
    assert state.attributes["reason"] == "mow_motor_spinup_failed"
    assert state.attributes["message"] == "Emergency stop: the mow motor didn't start"


async def test_mow_motor_spinup_on_its_own(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", {"id": "1", "type": "MOW_MOTOR_SPINUP_FAILED"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()
    assert fired == ["mow_motor_spinup_failed"]


async def test_docking_retry_is_on_the_way_home(hass: HomeAssistant, mower: Mower) -> None:
    for state in ("MOWING", "DOCKING", "UNDOCKING"):
        send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": state})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == LawnMowerActivity.RETURNING
    for state in ("DOCKING", "IDLE", "UNDOCKING"):
        send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": state})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == LawnMowerActivity.MOWING


async def test_event_before_the_first_robot_state(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mower: Mower = entry.runtime_data.mower
    mower._connected = True
    send(mower, "events/json", {"id": "1", "type": "BOOTED"})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == STATE_UNKNOWN
    assert hass.states.get("event.openmower_events").attributes["event_type"] == "booted"


async def test_last_event_survives_a_restart(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("event.openmower_events", "2026-10-05T10:00:00.000+00:00"),
                {
                    "last_event_type": "job_complete",
                    "last_event_attributes": {"severity": "info", "message": "All areas done"},
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mower: Mower = entry.runtime_data.mower
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    state = hass.states.get("event.openmower_events")
    assert state.state == "2026-10-05T10:00:00.000+00:00"
    assert state.attributes["event_type"] == "job_complete"
    assert state.attributes["message"] == "All areas done"


async def test_event_messages_follow_the_language(hass: HomeAssistant, mower: Mower) -> None:
    hass.config.language = "de"
    send(mower, "events/json", {"id": "1", "type": "DOCKING_FAILED", "reason": "dock_failed", "attempts": 3})
    await hass.async_block_till_done()
    state = hass.states.get("event.openmower_events")
    # the reason as the bundled reasons.json says it
    assert state.attributes["message"] == "Andocken nach 3 Versuchen fehlgeschlagen (kein Ladekontakt)"


@pytest.mark.parametrize("broken", ["_async_card_resource", "install_blueprint", "add_extra_js_url"])
async def test_the_card_or_blueprint_failing_leaves_the_mower(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, broken: str
) -> None:
    """A change of Home Assistant's dashboards or a full disk: the card or the blueprint is missing, the mower not."""
    entry.add_to_hass(hass)
    with patch(f"custom_components.mowbite.{broken}", side_effect=RuntimeError("changed")):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MOWER) is not None


async def test_lost_connection(hass: HomeAssistant, mower: Mower) -> None:
    assert hass.states.get(MOWER).state == LawnMowerActivity.DOCKED
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == STATE_UNKNOWN
    assert hass.states.get("sensor.openmower_battery").state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("service", "action"), [("pause", mower_module.ACTION_PAUSE), ("dock", mower_module.ACTION_HOME)]
)
async def test_a_stop_reaches_a_quiet_mower(hass: HomeAssistant, mower: Mower, service: str, action: str) -> None:
    """Connected, but robot_state stopped coming: the stop goes out, and whoever asked hears that nothing shows it."""
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING"})
    mower._state_at -= STALE_AFTER + 1
    mower.check()
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == STATE_UNKNOWN
    sent = AsyncMock()
    with (
        patch.object(mower, "async_action", sent),
        patch.object(mower_module, "STOP_ANSWER", 0.05),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call("lawn_mower", service, {ATTR_ENTITY_ID: MOWER}, blocking=True)
    assert err.value.translation_key == mower_module.NotStopped.key
    assert action in [call.args[0] for call in sent.await_args_list]
    mower._stopping.cancel()


@pytest.mark.parametrize("service", ["pause", "dock", "start_mowing"])
async def test_without_a_connection_nothing_fails_silently(hass: HomeAssistant, mower: Mower, service: str) -> None:
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    with patch.multiple(mower_module, STOP_REACH=0.02, STOP_REPEAT=0.01), pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("lawn_mower", service, {ATTR_ENTITY_ID: MOWER}, blocking=True)
    assert err.value.translation_key == "not_connected"


async def test_a_quiet_mower_isnt_started(hass: HomeAssistant, mower: Mower) -> None:
    send(mower, "actions/json", ACTIONS)
    mower._state_at -= STALE_AFTER + 1
    sent = AsyncMock()
    with patch.object(mower, "async_action", sent), pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("lawn_mower", "start_mowing", {ATTR_ENTITY_ID: MOWER}, blocking=True)
    assert err.value.translation_key == "action_unavailable"
    sent.assert_not_awaited()


async def test_a_start_the_connection_drops_is_told(hass: HomeAssistant, mower: Mower) -> None:
    with (
        patch.object(mower, "refusal", return_value=None),
        patch.object(mower, "async_action", AsyncMock(side_effect=mower_module.NotStarted)),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call("lawn_mower", "start_mowing", {ATTR_ENTITY_ID: MOWER}, blocking=True)
    assert err.value.translation_key == "not_started"


async def test_a_quiet_mower_shows_no_old_drive(hass: HomeAssistant, mower: Mower) -> None:
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_sub_state": "CALIBRATING"})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).attributes["driving_for"] == "calibrating"
    mower._state_at -= STALE_AFTER + 1
    mower.check()
    await hass.async_block_till_done()
    assert "driving_for" not in hass.states.get(MOWER).attributes


async def test_an_emergency_stop_at_rest_says_it_isnt_locked(hass: HomeAssistant, mower: Mower) -> None:
    stop = "button.openmower_stop_emergency_stop"
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "unset", "stop": True})
    await hass.async_block_till_done()
    notes = persistent_notification._async_get_or_create_notifications(hass)
    with patch.object(mower, "async_emergency_stop", AsyncMock(return_value=False)) as sent:
        await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: stop}, blocking=True)
        assert [note["message"] for note in notes.values() if "stop_at_rest" in note["notification_id"]] == [
            Texts("en")("stop_at_rest")
        ]
        # held it's locked, the note is gone
        sent.return_value = True
        await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: stop}, blocking=True)
        assert not any("stop_at_rest" in key for key in notes)
