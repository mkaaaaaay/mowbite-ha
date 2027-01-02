"""A mower running MowBite OS: the level of its interface, driving while idle, areas it skips, and its own schedule
and counts over rpc."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.mowbite import app as app_module
from custom_components.mowbite import planning as planning_module
from custom_components.mowbite.app import (
    next_start,
    schedule_changes,
    schedule_from_rpc,
    schedule_log_from_rpc,
    stats_from_rpc,
)
from custom_components.mowbite.const import CONF_APP_URL, DOMAIN, OS_API_BREAK
from custom_components.mowbite.events import Texts, interpret
from custom_components.mowbite.mower import Mower, RpcError
from custom_components.mowbite.reasons import Reasons

from .conftest import ACTIONS, ROBOT_STATE, app_status, send
from .test_init import _fired
from .test_planning import PLANNER_ANSWERS, FakeRpc, setup_mower

MOWER = "lawn_mower.openmower"
START = "mower_logic:idle/start_mowing"
SYSTEM = {"name": "mowbite-os", "version": "0.9.0", "platform": "tron", "schema": 3, "api": 53, "api_break": OS_API_BREAK}
SCHEDULE = {
    "schema": 1,
    "version": 7,
    "clock_ok": True,
    "clock_reason": None,
    "available": True,
    "reason": None,
    "next_start": 1795000000,
    "schedule": {
        "enabled": 0,
        "min_battery": 60,
        "skip_rain": 1,
        "skip_forecast": 0,
        "forecast_hours": 1,
        "skip_cold": 0,
        "min_temp": 5,
        "tz": "CET-1CEST,M3.5.0,M10.5.0/3",
        "plans": [{"days": [1, 3, 5], "time": "10:00", "areas": ["front"], "end": "12:00", "dark": 0, "sunset": 0, "fresh": 0}],
        "pause": None,
    },
    "sun": {"rise": None, "set": None},
}
STATS = {
    "schema": 1,
    "since": 1000,
    "from": 5000,
    "total": {"blade_s": 36000, "mowed_m": 5000.0, "driven_m": 1200.0, "runs": 12},
    "hours": [{"t": 7200, "blade_s": 1800, "mowed_m": 300.0, "driven_m": 50.0, "runs": 1}],
    "parts": [
        {"key": "blade", "due_h": 60, "base_blade_s": 7200, "done_at": 0},
        {"key": "clean", "due_h": 5, "base_blade_s": 0, "done_at": 0},
    ],
}
OS_METHODS = [
    *PLANNER_ANSWERS["rpc.methods"],
    "system.info",
    "schedule.get",
    "schedule.set",
    "schedule.log",
    "stats.get",
    "stats.part_done",
    "stats.part_due",
]


def os_answers(**more: Any) -> dict[str, Any]:
    return {**PLANNER_ANSWERS, "rpc.methods": OS_METHODS, "system.info": SYSTEM, **more}


async def test_the_interface_fits(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    mower = await setup_mower(hass, entry, FakeRpc(os_answers()))
    planning = entry.runtime_data.planning
    assert planning.os and planning.system["api"] == 53
    assert mower.refusal(START) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"api_mismatch_{entry.entry_id}") is None


async def test_another_level_of_the_interface(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """MowBite OS broke its interface since this integration: nothing that sets the mower moving or releases it
    goes out, stopping does, and a repair says to update."""
    rpc = FakeRpc(os_answers(**{"system.info": {**SYSTEM, "api_break": OS_API_BREAK + 1}}))
    mower = await setup_mower(hass, entry, rpc)
    send(mower, "actions/json", [{"action_id": action, "enabled": 1} for action in mower.actions])
    await hass.async_block_till_done()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"api_mismatch_{entry.entry_id}")
    assert issue is not None
    assert issue.translation_placeholders == {"name": "OpenMower", "os": str(OS_API_BREAK + 1), "own": str(OS_API_BREAK)}
    with patch.object(mower, "async_action", AsyncMock()) as action:
        with pytest.raises(HomeAssistantError) as err:
            await hass.services.async_call("lawn_mower", "start_mowing", {ATTR_ENTITY_ID: MOWER}, blocking=True)
        assert err.value.translation_key == "api_mismatch"
        assert mower.refusal("mower_logic:mowing/continue") == "api_mismatch"
        assert mower.refusal("mower_logic/reset_emergency") == "api_mismatch"
        action.assert_not_awaited()
        action.side_effect = lambda _: send(mower, "robot_state/json", ROBOT_STATE)
        for service, sent in (("pause", "mower_logic:mowing/pause"), ("dock", "mower_logic:mowing/abort_mowing")):
            await hass.services.async_call("lawn_mower", service, {ATTR_ENTITY_ID: MOWER}, blocking=True)
            assert action.await_args.args == (sent,)

    # updated to one that fits, the OS says its methods changed: asked again, the hold and the repair go
    rpc.answers["system.info"] = SYSTEM
    send(mower, "events/json", {"type": "METHODS_CHANGED", "added": [], "removed": [], "id": "m1"})
    await hass.async_block_till_done()
    assert mower.refusal(START) is None
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"api_mismatch_{entry.entry_id}") is None


async def test_held_until_the_level_is_known(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """A mower that offers system.info: nothing that sets it moving or releases it goes out before it answered, also
    after connecting again. Stopping does."""
    answers = os_answers()
    del answers["system.info"]
    rpc = FakeRpc(answers)
    mower = await setup_mower(hass, entry, rpc)
    send(mower, "actions/json", [{"action_id": action, "enabled": 1} for action in mower.actions])
    await hass.async_block_till_done()
    assert mower.refusal(START) == "action_unavailable"
    assert mower.refusal("mower_logic/reset_emergency") == "action_unavailable"
    assert mower.refusal("mower_logic:mowing/pause") is None
    rpc.answers["system.info"] = SYSTEM
    send(mower, "events/json", {"type": "METHODS_CHANGED", "added": [], "removed": [], "id": "m1"})
    await hass.async_block_till_done()
    assert mower.refusal(START) is None
    # connected again: unknown until it said it again
    del rpc.answers["system.info"]
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    assert mower.refusal(START) == "action_unavailable"


@pytest.mark.parametrize("gone", ["rpc.methods", "system.info"])
async def test_held_again_after_the_mower_started_anew(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, gone: str
) -> None:
    """Its broker stayed, MowBite OS came up anew, maybe as another version: held until it says what it is."""
    rpc = FakeRpc(os_answers())
    mower = await setup_mower(hass, entry, rpc)
    send(mower, "actions/json", [{"action_id": action, "enabled": 1} for action in mower.actions])
    await hass.async_block_till_done()
    assert mower.refusal(START) is None
    del rpc.answers[gone]
    send(mower, "events/json", {"type": "BOOTED", "id": "b1"})
    await hass.async_block_till_done()
    assert mower.refusal(START) == "action_unavailable"
    assert mower.refusal("mower_logic:mowing/pause") is None


@pytest.mark.parametrize("info", [{}, {"api_break": 1}])
async def test_an_answer_without_a_name_isnt_one(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, info: dict[str, Any]
) -> None:
    mower = await setup_mower(hass, entry, FakeRpc(os_answers(**{"system.info": info})))
    send(mower, "actions/json", [{"action_id": action, "enabled": 1} for action in mower.actions])
    await hass.async_block_till_done()
    assert mower.refusal(START) == "action_unavailable"


async def test_an_incomplete_list_releases_nothing(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """Known as MowBite OS, its list comes without rpc.methods and system.info while it starts: asked again."""
    rpc = FakeRpc(os_answers())
    mower = await setup_mower(hass, entry, rpc)
    send(mower, "actions/json", [{"action_id": action, "enabled": 1} for action in mower.actions])
    await hass.async_block_till_done()
    whole = rpc.answers["rpc.methods"]
    rpc.answers["rpc.methods"] = ["events.history", "params.set"]
    send(mower, "events/json", {"type": "BOOTED", "id": "b1"})
    await hass.async_block_till_done()
    assert mower.refusal(START) == "action_unavailable"
    assert not mower.takes_pause
    rpc.answers["rpc.methods"] = whole
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=planning_module.HELLO_RETRY + 1))
    await hass.async_block_till_done()
    assert mower.refusal(START) is None


async def test_a_level_that_isnt_a_number_doesnt_fit(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    rpc = FakeRpc(os_answers(**{"system.info": {**SYSTEM, "api_break": None}}))
    mower = await setup_mower(hass, entry, rpc)
    assert mower.refusal(START) == "api_mismatch"


async def test_openmower_is_never_held(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """No system.info, or one that isn't MowBite OS's: nothing to fit."""
    mower = await setup_mower(hass, entry, FakeRpc(PLANNER_ANSWERS))
    assert not entry.runtime_data.planning.os and mower.refusal(START) is None
    await hass.config_entries.async_unload(entry.entry_id)

    other = MockConfigEntry(domain=DOMAIN, title="Other", unique_id="other:1883/", data=dict(entry.data))
    rpc = FakeRpc(os_answers(**{"system.info": {"name": "something-else", "api_break": 9}}))
    mower = await setup_mower(hass, other, rpc)
    assert not other.runtime_data.planning.os and mower.refusal(START) is None


async def test_the_planner_comes_after_the_rest(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    """The OS lists its methods before its planner is up, then says they changed: asked again, the plans come."""
    late = os_answers()
    late["rpc.methods"] = [method for method in OS_METHODS if not method.startswith("planner.")]
    rpc = FakeRpc(late)
    mower = await setup_mower(hass, entry, rpc)
    send(mower, "map/json", {"areas": [{"id": "front", "properties": {"type": "mow"}, "outline": []}]})
    await hass.async_block_till_done()
    assert not any(method == "planner.plan" for method, _ in rpc.calls)
    rpc.answers["rpc.methods"] = OS_METHODS
    send(mower, "events/json", {"type": "METHODS_CHANGED", "added": ["planner.plan"], "removed": [], "id": "m1"})
    await hass.async_block_till_done()
    assert ("planner.plan", {"area_id": "front"}) in rpc.calls


async def test_system_info_asked_again(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, freezer: Any
) -> None:
    answers = os_answers()
    info = answers.pop("system.info")
    rpc = FakeRpc(answers)
    mower = await setup_mower(hass, entry, rpc)
    planning = entry.runtime_data.planning
    assert planning.system is None and planning.plan_method is None
    rpc.answers["system.info"] = info
    freezer.tick(timedelta(seconds=planning_module.HELLO_RETRY + 1))
    async_fire_time_changed(hass)
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    assert planning.os


@pytest.mark.parametrize(("doing", "shown"), [("DRIVING", "driving"), ("CALIBRATING", "calibrating"), ("SETUP", "setup"), ("ALIGNING", "aligning")])
async def test_driving_while_idle(hass: HomeAssistant, mower: Mower, doing: str, shown: str) -> None:
    """MowBite OS drives to a place, for a calibration or a setup step with its state IDLE: that's neither docked
    nor standing on the lawn."""
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_sub_state": doing})
    await hass.async_block_till_done()
    state = hass.states.get(MOWER)
    assert state.state == "unknown"
    assert state.attributes["driving_for"] == shown
    assert hass.states.get("sensor.openmower_state").state == shown
    # back to plain idle in the dock
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    state = hass.states.get(MOWER)
    assert state.state == "docked" and "driving_for" not in state.attributes
    assert hass.states.get("sensor.openmower_state").state == "idle"
    # another state's sub state is that state's own
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "DOCKING", "current_sub_state": doing})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == "returning"


async def test_waiting_for_the_plan(hass: HomeAssistant, mower: Mower) -> None:
    """The job stands until its area is planned: the state says so, the mower still mows for Home Assistant."""
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING", "current_sub_state": "PLANNING"})
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_state").state == "planning"
    assert hass.states.get(MOWER).state == "mowing"


def test_kernel_fell_back() -> None:
    event = {"type": "KERNEL_FELL_BACK", "severity": "warning", "reason": "SHA_MISMATCH", "release": "6.12.1"}
    kind, attributes = interpret(event, "IDLE", Texts("de", Reasons()))
    assert kind == "kernel_fell_back" and attributes["severity"] == "warning"
    assert attributes["message"].startswith("Kernel zurückgesetzt: ")
    assert attributes["release"] == "6.12.1"
    # without the app's words
    assert interpret(event, "IDLE", Texts("en"))[1]["message"].startswith("Kernel went back")


def test_firmware_of_a_board() -> None:
    event = {"type": "FIRMWARE_FAILED", "severity": "error", "resume": "user", "board": "chassis", "reason": "FIRMWARE_LOCKED"}
    kind, attributes = interpret(event, "IDLE", Texts("de"))
    assert (kind, attributes["severity"], attributes["board"]) == ("firmware_failed", "error", "chassis")
    assert attributes["message"].startswith("Firmware-Update fehlgeschlagen: die neue Firmware ist noch nicht fertig geprüft")
    assert interpret(event, "IDLE", Texts("en", Reasons()))[1]["message"] == "Firmware update failed: firmware locked"
    event = {"type": "FIRMWARE_UPDATED", "severity": "info", "resume": "auto", "board": None, "from": None, "to": "1.1"}
    kind, attributes = interpret(event, "IDLE", Texts("de"))
    assert (kind, attributes["message"], attributes["to"]) == ("firmware_updated", "Firmware aktualisiert", "1.1")
    assert not {"board", "from"} & set(attributes)


def test_alarm_settings() -> None:
    said = {}
    for what in ("off", "on", "paused", "resumed", "code_set", "code_removed", "code_locked", "changed"):
        event = {"type": "ALARM_SETTINGS", "what": what, "severity": "info", "resume": "auto", "x": 1.5, "y": 2.5}
        kind, attributes = interpret(event, "IDLE", Texts("de"))
        assert (kind, attributes["what"]) == ("alarm_settings", what)
        # where the mower stands stays in the app
        assert not {"x", "y"} & set(attributes)
        said[what] = attributes["message"]
    assert said["off"] == "Alarm ausgeschaltet" and said["changed"] == "Alarm-Einstellungen geändert"
    assert len(set(said.values())) == 8


async def test_idle_doing_something_unknown_is_not_docked(hass: HomeAssistant, mower: Mower) -> None:
    assert hass.states.get(MOWER).state == "docked"
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_sub_state": "DANCING"})
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == "unknown"
    assert hass.states.get("sensor.openmower_state").state == "unknown"


def test_an_area_skipped_because_it_cant_be_planned() -> None:
    en, de = Texts("en"), Texts("de")
    skipped = {"type": "AREA_SKIPPED", "area_id": "back", "area_name": "Back"}
    kind, attributes = interpret({**skipped, "reason": "BODY_OUT"}, "MOWING", en)
    assert kind == "area_skipped"
    assert attributes == {
        "severity": "warning",
        "message": "Area \"Back\" skipped: on its plan the mower would stick out past the area's edges",
        "reason": "BODY_OUT",
        "area_id": "back",
        "area_name": "Back",
    }
    assert interpret({**skipped, "reason": "NO_PLAN"}, "MOWING", de)[1]["message"] == (
        "Fläche „Back“ übersprungen: der Planer kann für diese Fläche keinen Plan erstellen"
    )
    assert interpret({"type": "AREA_SKIPPED", "reason": "START_UNREACHABLE"}, "MOWING", en)[1] == {
        "severity": "warning",
        "message": "Area skipped: no part of the plan can be reached from the mower",
        "reason": "START_UNREACHABLE",
    }
    # skipped by hand or by the schedule is no problem
    for reason, why in (("MANUAL", ""), ("SCHEDULE", ": the schedule")):
        attributes = interpret({**skipped, "reason": reason}, "MOWING", en)[1]
        assert attributes == {
            "severity": "info",
            "message": f'Area "Back" skipped{why}',
            "reason": reason,
            "area_id": "back",
            "area_name": "Back",
        }
    attributes = interpret(skipped, "MOWING", en)[1]
    assert attributes == {"severity": "info", "message": 'Area "Back" skipped', "area_name": "Back"}
    assert interpret({"type": "AREA_SKIPPED"}, "MOWING", en)[1] == {"severity": "info", "message": "Area skipped"}


def test_the_schedule_as_the_os_tells_it() -> None:
    schedule = schedule_from_rpc(SCHEDULE)
    assert schedule == {
        "enabled": False,
        "plans": 1,
        "starts": [{"days": [1, 3, 5], "time": "10:00", "end": "12:00", "areas": ["front"]}],
        "pause": None,
        "minbattery": 60,
        "skiprain": True,
        "skipforecast": False,
        "version": 7,
        "next_start": 1795000000,
    }
    berlin = ZoneInfo("Europe/Berlin")
    assert next_start(schedule, datetime(2026, 11, 23, 12, 0, tzinfo=berlin)) == datetime.fromtimestamp(1795000000, berlin)
    assert next_start({**schedule, "next_start": None}, datetime(2026, 11, 23, 12, 0, tzinfo=berlin)) is None
    paused = copy.deepcopy(SCHEDULE)
    paused["schedule"]["pause"] = {"until": "2026-12-01", "areas": ["front", 5]}
    assert schedule_from_rpc(paused)["pause"] == {"until": "2026-12-01", "areas": ["front"]}
    for bad in (None, {}, {"schedule": []}, {"schedule": {"enabled": "1"}}):
        assert schedule_from_rpc(bad) is None

    assert schedule_changes({"enabled": "1", "minbattery": "40", "skiprain": "0"}) == {
        "enabled": 1,
        "min_battery": 40,
        "skip_rain": 0,
    }
    assert schedule_changes({"pause": "2026-11-23 all"}) == {"pause": {"until": "2026-11-23", "areas": "all"}}
    assert schedule_changes({"pause": None}) == {"pause": None}


def test_the_log_and_the_counts_as_the_os_tells_them() -> None:
    entries = [
        {"t": 300, "what": "skip_rain", "detail": None, "more": None, "at": "10:00"},
        {"t": 100, "what": "started", "detail": None, "more": None, "at": "10:00"},
        {"t": 200, "what": "skip_clock", "detail": "never_synced", "more": None, "at": "10:00"},
        {"t": 400, "what": "paused_area", "detail": "front", "more": None, "at": None},
        "nope",
    ]
    assert schedule_log_from_rpc({"entries": entries}) == {"started": 100, "skipped": 300, "skip_reason": "rain"}
    assert schedule_log_from_rpc({"entries": "nope"}) is None

    stats = stats_from_rpc(STATS)
    assert stats["total"] == {"blade": 36000, "mowed": 5000, "driven": 1200, "runs": 12}
    assert stats["hours"] == [{"t": 7200, "blade": 1800, "mowed": 300, "driven": 50, "runs": 1}]
    assert stats["parts"] == {
        "blade": {"due_hours": 60, "base_blade": 7200, "done_at": 0},
        "clean": {"due_hours": 5, "base_blade": 0, "done_at": 0},
    }
    assert stats_from_rpc({"total": {"blade_s": "many"}}) is None
    assert stats_from_rpc(None) is None


ENTITIES = (
    "button.openmower_blades_changed",
    "button.openmower_skip_today",
    "switch.openmower_mow_on_schedule",
    "number.openmower_start_from_battery_level",
    "number.openmower_blade_change_every",
    "sensor.openmower_next_scheduled_start",
)


async def os_mower(
    hass: HomeAssistant, entry: MockConfigEntry, rpc: FakeRpc, aioclient_mock: AiohttpClientMocker | None = None
) -> Mower:
    """A mower on MowBite OS with what's off at first switched on, set up again once it's known as one."""
    mower = await setup_mower(hass, entry, rpc)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    for entity_id in ENTITIES:
        assert registry.async_get(entity_id) is not None, entity_id
        registry.async_update_entity(entity_id, disabled_by=None)
    if aioclient_mock is not None:
        aioclient_mock.mock_calls.clear()
    with patch.object(Mower, "async_rpc", rpc):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    mower = entry.runtime_data.mower
    mower.async_rpc = rpc  # type: ignore[method-assign]
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    return mower


def schedule_rpc() -> tuple[dict[str, Any], Any, Any]:
    kept = copy.deepcopy(SCHEDULE)

    def get(params: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(kept)

    def change(params: dict[str, Any]) -> dict[str, Any]:
        if params.get("version") != kept["version"]:
            raise RpcError("changed meanwhile", -32001)
        kept["schedule"].update(params["schedule"])
        kept["version"] += 1
        return copy.deepcopy(kept)

    return kept, get, change


async def test_schedule_and_counts_over_rpc(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry, no_connection: None
) -> None:
    """The OS has its own schedule and counts: read and changed there, also with a MowBite address set, whose
    container rests on such a mower."""
    url = "http://openmower:8082"
    aioclient_mock.get(url + "/cgi-bin/settings", json={})
    app_status(aioclient_mock, url, {"/version.json": '{"version": "1.4.0"}'})
    entry = MockConfigEntry(
        domain=DOMAIN, title="OpenMower", unique_id=entry.unique_id, data=dict(entry.data), options={CONF_APP_URL: url}
    )
    kept, get, change = schedule_rpc()
    parts = copy.deepcopy(STATS)

    def part_due(params: dict[str, Any]) -> dict[str, Any]:
        next(part for part in parts["parts"] if part["key"] == params["part"])["due_h"] = params["hours"]
        return copy.deepcopy(parts)

    rpc = FakeRpc(
        os_answers(
            **{
                "schedule.get": get,
                "schedule.set": change,
                "schedule.log": {"entries": [{"t": 300, "what": "skip_clock", "detail": None, "more": None, "at": "10:00"}]},
                "stats.get": lambda params: copy.deepcopy(parts),
                "stats.part_due": part_due,
            }
        )
    )
    await os_mower(hass, entry, rpc, aioclient_mock)

    assert hass.states.get("switch.openmower_mow_on_schedule").state == "off"
    assert hass.states.get("number.openmower_start_from_battery_level").state == "60"
    assert hass.states.get("number.openmower_blade_change_every").state == "60"
    assert hass.states.get("sensor.openmower_last_skipped_start").state == "clock"
    assert hass.states.get("sensor.openmower_next_scheduled_start").state == dt_util.utc_from_timestamp(1795000000).isoformat()

    rpc.calls.clear()
    await hass.services.async_call("switch", "turn_on", {ATTR_ENTITY_ID: "switch.openmower_mow_on_schedule"}, blocking=True)
    # only the key that changes, with the version it was read at
    assert ("schedule.set", {"schedule": {"enabled": 1}, "version": 7}) in rpc.calls
    assert hass.states.get("switch.openmower_mow_on_schedule").state == "on"
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.openmower_skip_today"}, blocking=True)
    today = dt_util.now().date().isoformat()
    assert kept["schedule"]["pause"] == {"until": today, "areas": "all"}
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: "number.openmower_blade_change_every", "value": 80}, blocking=True
    )
    assert ("stats.part_due", {"part": "blade", "hours": 80}) in rpc.calls
    assert hass.states.get("number.openmower_blade_change_every").state == "80"

    # nothing of it asked or saved in the app's container, also not right after a restart before the mower told
    # what it offers
    asked = [str(call[1]) for call in aioclient_mock.mock_calls]
    assert asked and not any("/cgi-bin/schedule" in path or "/cgi-bin/stats" in path for path in asked)


async def test_what_the_os_told_goes_a_while_after_its_last_answer(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    there = True

    def get(params: dict[str, Any]) -> dict[str, Any]:
        if not there:
            raise RpcError("no provider", -32601)
        return copy.deepcopy(SCHEDULE)

    await os_mower(hass, entry, FakeRpc(os_answers(**{"schedule.get": get, "stats.get": STATS})))
    status = entry.runtime_data.status
    assert hass.states.get("switch.openmower_mow_on_schedule").state == "off"
    there = False
    now = app_module.time.monotonic()
    with patch.object(app_module.time, "monotonic", return_value=now + app_module.AGING_AFTER - 1):
        await status.async_refresh_mower()
        assert hass.states.get("switch.openmower_mow_on_schedule").state == "off"
    with patch.object(app_module.time, "monotonic", return_value=now + app_module.AGING_AFTER + 1):
        await status.async_refresh_mower()
    assert hass.states.get("switch.openmower_mow_on_schedule").state == "unavailable"
    # the counts went on coming
    assert hass.states.get("number.openmower_blade_change_every").state == "60"
    there = True
    await status.async_refresh_mower()
    assert hass.states.get("switch.openmower_mow_on_schedule").state == "off"


async def test_the_os_doesnt_take_a_change(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    _, get, _ = schedule_rpc()

    def refuse(params: dict[str, Any]) -> dict[str, Any]:
        raise RpcError("min_battery out of range", -32602, {"field": "min_battery", "reason": "range"})

    rpc = FakeRpc(os_answers(**{"schedule.get": get, "schedule.set": refuse, "stats.get": STATS}))
    await os_mower(hass, entry, rpc)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "number", "set_value", {ATTR_ENTITY_ID: "number.openmower_start_from_battery_level", "value": 40}, blocking=True
        )
    assert err.value.translation_key == "app_refused"
    assert hass.states.get("number.openmower_start_from_battery_level").state == "60"


OPENMOWER_METHODS = [*PLANNER_ANSWERS["rpc.methods"], "params.set"]


async def came_back(hass: HomeAssistant, mower: Mower) -> None:
    """The connection went and is there again, as after a restart of the mower."""
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()


async def os_mower_with_app(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry
) -> tuple[Mower, MockConfigEntry, FakeRpc]:
    """A mower on MowBite OS, its app's container still has the schedule and the counts from before."""
    url = "http://openmower:8082"
    aioclient_mock.get(url + "/cgi-bin/settings", json={})
    app_status(
        aioclient_mock,
        url,
        {
            "/version.json": '{"version": "1.4.0"}',
            "/cgi-bin/schedule": "enabled 1\nminbattery 35\nskiprain 1\ntz CET-1\nplan 1 10:00 front\n",
            "/cgi-bin/stats": "since 1000\ntotal 36000 5000.0 1200.0 12\nmaint blade 90 7200 0\nmaint clean 5 0 0\n",
        },
    )
    entry = MockConfigEntry(
        domain=DOMAIN, title="OpenMower", unique_id=entry.unique_id, data=dict(entry.data), options={CONF_APP_URL: url}
    )
    _, get, change = schedule_rpc()
    rpc = FakeRpc(
        os_answers(
            **{
                "rpc.methods": [*OS_METHODS, "alarm.get"],
                "schedule.get": get,
                "schedule.set": change,
                "stats.get": STATS,
                "alarm.get": ALARM_TAKEN,
            }
        )
    )
    return await os_mower(hass, entry, rpc, aioclient_mock), entry, rpc


def back_to_openmower(rpc: FakeRpc) -> None:
    rpc.answers = {**PLANNER_ANSWERS, "rpc.methods": OPENMOWER_METHODS}


def shown(hass: HomeAssistant) -> tuple[str, ...]:
    return tuple(
        hass.states.get(entity_id).state
        for entity_id in (
            "switch.openmower_mow_on_schedule",
            "number.openmower_start_from_battery_level",
            "number.openmower_blade_change_every",
        )
    )


def asked_app(aioclient_mock: AiohttpClientMocker) -> bool:
    return any("/cgi-bin/schedule" in str(call[1]) or "/cgi-bin/stats" in str(call[1]) for call in aioclient_mock.mock_calls)


async def test_back_to_openmower(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry, no_connection: None
) -> None:
    """The schedule and the counts come from the app again at once and are saved there, the last alarm is gone,
    OpenMower takes its pause and starting is free."""
    mower, entry, rpc = await os_mower_with_app(hass, aioclient_mock, entry)
    assert shown(hass) == ("off", "60", "60")
    assert hass.states.get(THEFT).state == "on"
    assert not asked_app(aioclient_mock) and not mower.takes_pause
    stop = "button.openmower_stop_emergency_stop"
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "open", "stop": True})
    await hass.async_block_till_done()
    assert hass.states.get(stop).state != "unavailable"

    back_to_openmower(rpc)
    # OpenMower's broker says nothing about it
    mower.takes_stop = None
    await came_back(hass, mower)
    assert hass.states.get(stop).state == "unavailable"
    assert shown(hass) == ("on", "35", "90")
    assert hass.states.get(THEFT).state == "unavailable"
    send(mower, "actions/json", ACTIONS)
    assert mower.takes_pause and mower.refusal(START) is None
    features = entry.runtime_data.features
    assert [f for f in features.seen if f.startswith("rpc:")] == sorted(f"rpc:{m}" for m in OPENMOWER_METHODS)
    assert features.has("app:schedule")

    rpc.calls.clear()
    aioclient_mock.post("http://openmower:8082/cgi-bin/schedule", text="enabled 0\nminbattery 35\nplan 1 10:00 front\n")
    await hass.services.async_call("switch", "turn_off", {ATTR_ENTITY_ID: "switch.openmower_mow_on_schedule"}, blocking=True)
    assert shown(hass)[0] == "off"
    assert not any(method.startswith("schedule.") for method, _ in rpc.calls)

    # still so after a restart of Home Assistant while the mower is off
    aioclient_mock.mock_calls.clear()
    with patch.object(Mower, "async_rpc", AsyncMock(side_effect=TimeoutError)):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert shown(hass) == ("on", "35", "90")
    assert entry.runtime_data.mower.takes_pause


async def test_back_to_openmower_without_a_planner_or_the_app(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry, no_connection: None
) -> None:
    """Nothing MowBite OS told stays, also when neither OpenMower nor the app has something in its place. What isn't
    an rpc is kept, and the rest is forgotten for good though nothing new came."""
    mower, entry, rpc = await os_mower_with_app(hass, aioclient_mock, entry)
    features, planning = entry.runtime_data.features, entry.runtime_data.planning
    send(mower, "map/json", {"areas": [{"id": "front", "properties": {"type": "mow"}, "outline": []}]})
    await hass.async_block_till_done()
    assert "front" in planning.plans
    others = [f for f in features.seen if not f.startswith("rpc:")]
    assert any(f.startswith("action:") for f in others)
    assert hass.states.get("select.openmower_fill_pattern").state != "unavailable" and planning.leftovers is not None
    await features.async_flush()
    aioclient_mock.clear_requests()
    app_status(aioclient_mock, "http://openmower:8082")
    aioclient_mock.get("http://openmower:8082/cgi-bin/settings", json={})
    rpc.answers = {"rpc.methods": ["rpc.methods"]}
    await came_back(hass, mower)
    assert shown(hass) == ("unavailable",) * 3
    assert hass.states.get("select.openmower_fill_pattern").state in ("unavailable", "unknown")
    assert (planning.settings, planning.interface, planning.leftovers, planning.drive) == (None,) * 4
    assert planning.plans == {}
    assert features.seen == sorted([*others, "rpc:rpc.methods"])
    with patch.object(Mower, "async_rpc", AsyncMock(side_effect=TimeoutError)):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert not entry.runtime_data.features.has("rpc:system.info")


async def test_the_apps_schedule_is_as_old_as_its_own_answer(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry, no_connection: None
) -> None:
    """MowBite OS answered long ago: what the app told since stays all the same."""
    _, entry, _ = await os_mower_with_app(hass, aioclient_mock, entry)
    status = entry.runtime_data.status
    for name in status._answered_at:
        status._answered_at[name] -= app_module.AGING_AFTER + 1
    assert "schedule" in status._answered_at
    with patch.object(status, "_refresh"):
        status.leave_mower()
    status.schedule = {"enabled": "1"}
    status._age([])
    assert status.schedule is not None
    await hass.async_block_till_done()


async def test_back_to_openmower_while_home_assistant_was_off(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry, no_connection: None
) -> None:
    _, entry, rpc = await os_mower_with_app(hass, aioclient_mock, entry)
    back_to_openmower(rpc)
    with patch.object(Mower, "async_rpc", rpc):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert not asked_app(aioclient_mock)
        mower = entry.runtime_data.mower
        await came_back(hass, mower)
    assert shown(hass) == ("on", "35", "90")
    assert not entry.runtime_data.features.has("rpc:system.info")


@pytest.mark.parametrize(
    "methods",
    [
        None,
        [],
        # not all of it is there yet
        ["mowing.plan"],
        # a part of MowBite OS is gone, it's MowBite OS all the same
        ["rpc.methods", "system.info"],
    ],
)
async def test_still_mowbite_os(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    no_connection: None,
    methods: list[str] | None,
) -> None:
    """Without an answer, or with one that doesn't say it's OpenMower, nothing is forgotten: the app's container
    isn't asked, what was told stays for its time."""
    mower, entry, rpc = await os_mower_with_app(hass, aioclient_mock, entry)
    seen = entry.runtime_data.features.seen
    del rpc.answers["rpc.methods"]
    if methods is not None:
        rpc.answers["rpc.methods"] = methods
    await came_back(hass, mower)
    assert entry.runtime_data.features.seen == seen
    await entry.runtime_data.status.async_refresh()
    await hass.async_block_till_done()
    assert shown(hass) == ("off", "60", "60") and hass.states.get(THEFT).state == "on"
    assert not asked_app(aioclient_mock)


def sight(**fields: object) -> dict[str, object]:
    return {"id": "s1", "t": 1.0, "type": "OBSTACLE_SIGHT", "severity": "info", "resume": "auto", "source": "stereo", **fields}


async def test_obstacle_sight_sensor_comes_with_the_mower_listing_it(hass: HomeAssistant, mower: Mower) -> None:
    assert hass.states.get("sensor.openmower_obstacle_detection") is None
    send(mower, "sensor_infos/json", [{"sensor_id": "os_obstacle_sight", "sensor_name": "Obstacle sight"}])
    send(mower, "sensors/os_obstacle_sight/data", "TOO_DARK")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_obstacle_detection").state == "too_dark"
    send(mower, "sensors/os_obstacle_sight/data", "ok")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_obstacle_detection").state == "ok"
    # the logic gets no status from the detection (api 101)
    send(mower, "sensors/os_obstacle_sight/data", "STATUS_MISSING")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_obstacle_detection").state == "status_missing"
    # a reason this integration doesn't know yet
    send(mower, "sensors/os_obstacle_sight/data", "FOGGED")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.openmower_obstacle_detection").state == "unknown"


def test_obstacle_sight_events() -> None:
    texts = Texts("en")
    lost = interpret(sight(ok=False, reason="TOO_DARK"), "MOWING", texts)
    assert lost[0] == "obstacle_sight"
    assert lost[1]["severity"] == "info"
    assert lost[1]["message"] == "Obstacle detection can't see: too dark to see"
    back = interpret(sight(ok=True), "MOWING", texts)
    assert (back[0], back[1]["message"]) == ("obstacle_sight", "Obstacle detection sees again")
    start = interpret(sight(ok=False, reason="COVERED", at_start=True, severity="warning"), "UNDOCKING", texts)
    assert start[0] == "started_without_sight"
    assert start[1]["severity"] == "warning"
    assert start[1]["message"] == "Mowing started while obstacle detection can't see: the lens is covered or dirty"
    assert start[1]["source"] == "stereo"


def test_obstacle_status_missing_events() -> None:
    texts = Texts("en")
    missing = {"id": "m1", "t": 1.0, "type": "OBSTACLE_STATUS_MISSING", "severity": "warning", "resume": "auto", "age_s": 3.2}
    lost = interpret(missing, "MOWING", texts)
    assert lost[0] == "obstacle_status_missing"
    assert (lost[1]["severity"], lost[1]["message"], lost[1]["age_s"]) == ("warning", "Obstacle detection not reporting", 3.2)
    back = interpret({**missing, "severity": "info", "ok": True, "age_s": None}, "MOWING", texts)
    assert back[0] == "obstacle_status_missing"
    assert (back[1]["severity"], back[1]["message"], back[1]["ok"]) == ("info", "Obstacle detection reports again", True)
    assert interpret({**missing, "ok": True}, "MOWING", Texts("de"))[1]["message"] == "Hinderniserkennung meldet sich wieder"


@pytest.mark.parametrize(
    ("event", "event_type", "severity", "message"),
    [
        (
            {"type": "CELLULAR_LIMIT", "severity": "info", "percent": 80, "used_mb": 820, "limit_mb": 1024, "month": "2026-12"},
            "cellular_limit",
            "info",
            "80 % of the data limit used",
        ),
        (
            {"type": "CELLULAR_LIMIT", "severity": "warning", "percent": 100, "used_mb": 1024, "limit_mb": 1024, "month": "2026-12"},
            "cellular_limit",
            "warning",
            "Data limit used up, mobile data blocked",
        ),
        (
            {"type": "DOCKING_REALIGN", "severity": "info", "cause": "gate", "correction": 1, "of": 2},
            "docking_realign",
            "info",
            "Docking: lining up again (1 of 2), it came off the line in front of the dock",
        ),
        (
            {"type": "DOCK_MOVED", "severity": "warning", "reason": "STATION_MOVED", "along": 0.3, "across": 0.2},
            "dock_moved",
            "warning",
            "Dock moved?: it docked clearly off the recorded dock several times in a row",
        ),
        (
            {"type": "DOCK_CONTACTS_CHECK", "severity": "warning", "reason": "CONTACTS_CHECK", "losses": 3, "nudges": 1},
            "dock_contacts_check",
            "warning",
            "Check the charging contacts: charging often starts late, the contact drops, or it has to drive onto the contacts again",
        ),
        ({"type": "OPENMOWER_SWITCH", "severity": "info", "reason": "BACK"}, "openmower_switch", "info", "Going back to OpenMower"),
    ],
)
def test_docking_and_host_events(event: dict, event_type: str, severity: str, message: str) -> None:
    fired = interpret({"id": "d1", "t": 1.0, "resume": "auto", **event}, "DOCKING", Texts("en"))
    assert (fired[0], fired[1]["severity"], fired[1]["message"]) == (event_type, severity, message)


PIECE = {"area_id": "a1", "area_name": "Front", "path": 3, "first": 10, "last": 14, "x": 1.0, "y": 2.0}


@pytest.mark.parametrize(
    ("event", "event_type", "severity", "en", "de"),
    [
        (
            {"type": "PIECE_LEFT_OUT", "severity": "warning", "reason": "POSITION_UNSTABLE", "times": 2, "retry": True,
             "left_out": 1.5, "message": "lost the position twice here", **PIECE},
            "piece_left_out",
            "warning",
            "Piece left out: lost the position twice here",
            "Stück ausgelassen: lost the position twice here",
        ),
        (
            {"type": "PIECE_LEFT_OUT", "severity": "info", "reason": "MANUAL", "retry": False, "left_out": 0.8, **PIECE},
            "piece_left_out",
            "info",
            "Piece left out",
            "Stück ausgelassen",
        ),
        ({"type": "PIECE_MOWED", **PIECE}, "piece_mowed", "info", "Piece left out mowed", "Ausgelassenes Stück nachgemäht"),
        (
            {"type": "TALK_STARTED", "severity": "info", "resume": "auto"},
            "talk_started",
            "info",
            "Someone talks over the mower's speaker",
            "Jemand spricht über den Lautsprecher des Mähers",
        ),
        (
            {"type": "TALK_ENDED", "severity": "info", "reason": "TIME", "seconds": 600.0, "detail": ""},
            "talk_ended",
            "info",
            "Talking over the speaker ended",
            "Sprechen über den Lautsprecher beendet",
        ),
        (
            {"type": "WAITING_FOR_SIGHT", "severity": "warning", "resume": "auto", "reason": "TOO_DARK"},
            "waiting_for_sight",
            "warning",
            "Waiting for the sensor behind to see: too dark",
            "Wartet, bis der Sensor hinten sieht: too dark",
        ),
        (
            {"type": "CHARGING_LOST", "severity": "warning", "resume": "user", "reason": "NO_CHARGE_CURRENT",
             "current": 0.0, "limit": 0.5, "message": "in the dock, but no charge current"},
            "charging_lost",
            "warning",
            "Not charging: in the dock, but no charge current",
            "Lädt nicht: in the dock, but no charge current",
        ),
        (
            {"type": "CHARGING_SLOW", "severity": "info", "resume": "auto", "current": 0.2, "limit": 0.5,
             "battery_percentage": 3},
            "charging_slow",
            "info",
            "Charging only slowly (battery cold or deeply discharged)",
            "Lädt nur schwach (Akku kalt oder tiefentladen)",
        ),
        (
            {"type": "JOB_COMPLETE", "left_out_pieces": 2, "left_out": 3.45},
            "job_complete",
            "info",
            "All areas done. 2 pieces left out (3.5 m)",
            "Alle Flächen fertig. 2 Stücke ausgelassen (3,5 m)",
        ),
        (
            {"type": "JOB_COMPLETE", "left_out_pieces": 1, "left_out": 0.6},
            "job_complete",
            "info",
            "All areas done. 1 piece left out (0.6 m)",
            "Alle Flächen fertig. 1 Stück ausgelassen (0,6 m)",
        ),
        ({"type": "JOB_COMPLETE", "left_out_pieces": 0}, "job_complete", "info", "All areas done", "Alle Flächen fertig"),
        (
            {"type": "JOB_RESET", "left_out_pieces": 3},
            "job_reset",
            "info",
            "Interrupted job dropped, the next start begins from the start. 3 pieces left out",
            "Unterbrochener Job verworfen, der nächste Start beginnt von vorne. 3 Stücke ausgelassen",
        ),
    ],
)
def test_left_out_and_talk_events(event: dict, event_type: str, severity: str, en: str, de: str) -> None:
    """Without reasons.json texts: the head, the event's english message for a reason other than MANUAL."""
    full = {"id": "p1", "t": 1.0, **event}
    for texts, message in ((Texts("en", Reasons()), en), (Texts("de", Reasons()), de)):
        fired = interpret(full, "MOWING", texts)
        assert (fired[0], fired[1]["severity"], fired[1]["message"]) == (event_type, severity, message)


def test_left_out_attributes() -> None:
    fired = interpret(
        {"id": "p1", "t": 1.0, "type": "PIECE_LEFT_OUT", "reason": "POSITION_UNSTABLE", "retry": True, "left_out": 1.5,
         **PIECE},
        "MOWING",
        Texts("en"),
    )[1]
    assert {k: fired[k] for k in ("area_name", "retry", "left_out", "path", "reason")} == {
        "area_name": "Front", "retry": True, "left_out": 1.5, "path": 3, "reason": "POSITION_UNSTABLE"
    }
    done = interpret({"type": "JOB_COMPLETE", "left_out_pieces": 2, "left_out": 3.45}, None, Texts("en"))[1]
    assert (done["left_out_pieces"], done["left_out"]) == (2, 3.45)
    assert "left_out" not in interpret({"type": "JOB_COMPLETE"}, None, Texts("en"))[1]


def test_charging_lost_with_the_apps_words() -> None:
    fired = interpret(
        {"id": "c1", "t": 1.0, "type": "CHARGING_LOST", "severity": "warning", "resume": "user",
         "reason": "NO_DOCK_CONTACT", "battery_percentage": 40},
        "IDLE",
        Texts("en"),
    )
    assert fired[0] == "charging_lost"
    assert fired[1]["message"].startswith("Not charging (40 %)")
    assert fired[1]["battery_percentage"] == 40


async def test_piece_left_out_fires(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", {"id": "p1", "t": 1.0, "type": "PIECE_LEFT_OUT", "severity": "warning",
                                "reason": "POSITION_UNSTABLE", "retry": True, "left_out": 1.5, **PIECE})
    await hass.async_block_till_done()
    assert fired == ["piece_left_out"]


async def test_obstacle_status_missing_fires(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", {"id": "m1", "t": 1.0, "type": "OBSTACLE_STATUS_MISSING", "severity": "warning", "age_s": 3.0})
    await hass.async_block_till_done()
    assert fired == ["obstacle_status_missing"]


async def test_started_without_sight_fires(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", sight(ok=False, reason="NO_SIGNAL", at_start=True, severity="warning"))
    await hass.async_block_till_done()
    assert fired == ["started_without_sight"]
    assert hass.states.get("event.openmower_events").attributes["reason"] == "NO_SIGNAL"


def alarm(**fields: object) -> dict[str, object]:
    return {"id": "a1", "t": 1.0, "type": "ALARM", "x": 1.0, "y": 2.0, "since": 1795000000, "resume": "user", **fields}


ALARM_NONE = {"state": "none", "since": None, "reason": None, "distance": None, "limit": None, "position": None}
ALARM_TAKEN = {
    "state": "taken",
    "since": 1795000000,
    "reason": "FAR_FROM_DOCK",
    "distance": 42.0,
    "limit": 30,
    "position": {"lat": 52.26, "lon": 10.52, "accuracy": 3.0, "t": 1795000100},
}
THEFT = "binary_sensor.openmower_theft_alarm"


def test_alarm_events() -> None:
    texts = Texts("en")
    moved = interpret(alarm(state="moved", reason="LIFTED", severity="warning"), "IDLE", texts)
    assert moved[0] == "alarm"
    assert moved[1]["message"] == "Alarm: lifted in the dock"
    assert (moved[1]["severity"], moved[1]["alarm"], moved[1]["reason"]) == ("warning", "moved", "LIFTED")
    taken = interpret(alarm(state="taken", reason="OUTSIDE_AREAS", severity="error", distance=3.5, limit=2), "IDLE", texts)
    assert taken[0] == "alarm"
    assert taken[1]["message"] == "Alarm: more than 2 m outside the areas it may drive in, maybe carried off"
    assert (taken[1]["severity"], taken[1]["alarm"], taken[1]["distance"], taken[1]["limit"]) == ("error", "taken", 3.5, 2)
    cleared = interpret(alarm(state="none", reason="CLEARED", severity="info", since=None, client="app"), "IDLE", texts)
    assert (cleared[0], cleared[1]["message"], cleared[1]["severity"]) == ("alarm_cleared", "Alarm cleared", "info")
    cellular = interpret({"id": "c1", "t": 1.0, "type": "CELLULAR", "severity": "info", "cellular": {"state": "online"}}, "IDLE", texts)
    assert (cellular[0], cellular[1]["message"]) == ("cellular", "Mobile connection changed")
    assert "cellular" not in cellular[1]


async def test_no_theft_alarm_without_alarm_get(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    await setup_mower(hass, entry, FakeRpc(os_answers()))
    assert hass.states.get(THEFT) is None


async def test_theft_alarm(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """Asked when the mower comes, again after each ALARM event; the last answer stays while the mower is gone, its
    position never shows."""
    rpc = FakeRpc(os_answers(**{"rpc.methods": [*OS_METHODS, "alarm.get", "alarm.clear"], "alarm.get": ALARM_NONE}))
    mower = await setup_mower(hass, entry, rpc)
    assert ("alarm.get", {}) in rpc.calls
    assert hass.states.get(THEFT).state == "off"
    assert hass.states.get(THEFT).attributes.get("alarm") is None

    fired = _fired(hass)
    rpc.answers["alarm.get"] = ALARM_TAKEN
    send(mower, "events/json", alarm(state="taken", reason="FAR_FROM_DOCK", severity="error", distance=42.0, limit=30))
    await hass.async_block_till_done()
    assert fired == ["alarm"]
    state = hass.states.get(THEFT)
    assert state.state == "on"
    assert state.attributes["alarm"] == "taken"
    assert state.attributes["reason"] == "FAR_FROM_DOCK"
    assert (state.attributes["distance"], state.attributes["limit"]) == (42.0, 30.0)
    assert dt_util.parse_datetime(state.attributes["since"]) == dt_util.utc_from_timestamp(1795000000)
    assert not {"position", "lat", "lon"} & set(state.attributes)
    assert not any(method == "alarm.clear" for method, _ in rpc.calls)

    # carried out of reach: the alarm stays on
    mower._connected = False
    mower.check()
    await hass.async_block_till_done()
    assert hass.states.get(MOWER).state == "unknown"
    assert hass.states.get(THEFT).state == "on"

    # cleared in the app while Home Assistant wasn't connected: asked again when the mower comes back
    rpc.answers["alarm.get"] = ALARM_NONE
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    assert hass.states.get(THEFT).state == "off"


async def test_a_theft_alarm_from_its_event_alone(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """Carried off it may be out of reach before it's asked: on by the event, asked again until it answers."""
    rpc = FakeRpc(os_answers(**{"rpc.methods": [*OS_METHODS, "alarm.get"], "alarm.get": ALARM_NONE}))
    mower = await setup_mower(hass, entry, rpc)
    assert hass.states.get(THEFT).state == "off"
    del rpc.answers["alarm.get"]
    send(mower, "events/json", alarm(state="taken", reason="FAR_FROM_DOCK", severity="error", distance=42.0, limit=30))
    await hass.async_block_till_done()
    state = hass.states.get(THEFT)
    assert state.state == "on" and state.attributes["reason"] == "FAR_FROM_DOCK"
    assert dt_util.parse_datetime(state.attributes["since"]) == dt_util.utc_from_timestamp(1795000000)
    # cleared, and the answer to that lost: asked again after a while
    rpc.calls.clear()
    send(mower, "events/json", {**alarm(state="none", reason="CLEARED"), "id": "a2"})
    await hass.async_block_till_done()
    assert hass.states.get(THEFT).state == "on" and ("alarm.get", {}) in rpc.calls
    rpc.answers["alarm.get"] = ALARM_NONE
    with patch("custom_components.mowbite.asked.RETRY", 0):
        send(mower, "robot_state/json", ROBOT_STATE)
        await hass.async_block_till_done()
    assert hass.states.get(THEFT).state == "off"
