"""The contract check (scripts/contract_check.py) against what the tests know the mower sends."""

from __future__ import annotations

import json
from typing import Any

from scripts.contract_check import (
    DIFFERENT,
    MISSING,
    OK,
    SKIPPED,
    Listening,
    Result,
    check_app,
    check_events,
    check_mqtt,
    check_rpc,
)

from .conftest import ACTIONS, ROBOT_STATE
from .test_planning import MAP, PLANNER_ANSWERS, FakeRpc

# what only reads: the check must never ask anything else
READING = {
    "rpc.methods",
    "events.history",
    "events.history.list",
    "position.history",
    "position.history.list",
    "logs.recent",
    "planner.settings",
    "planner.plan",
    "mowing.plan",
    "planner.leftovers",
    "planner.drive",
    "planner.log",
    "alarm.get",
}


def listening(**topics: Any) -> Listening:
    """A mower that got these messages, topic names with / as __."""
    mower = Listening("mower.local", 1883, None, None, "")
    mower._connected = True
    for topic, payload in topics.items():
        mower.handle(topic.replace("__", "/"), json.dumps(payload).encode())
    return mower


def by_name(results: list[Result]) -> dict[str, list[Result]]:
    """The results by what follows "3.7 <part> " in their point."""
    out: dict[str, list[Result]] = {}
    for r in results:
        out.setdefault(r.point.split(" ", 2)[2], []).append(r)
    return out


def status(results: dict[str, list[Result]], name: str) -> str:
    return results[name][0].status


def test_what_the_simulator_sends() -> None:
    mower = listening(robot_state__json=ROBOT_STATE, actions__json=ACTIONS, map__json=MAP)
    mower.handle(
        "position/json", json.dumps({"x": 1, "y": 2, "heading": 0, "attributes": {"job_id": "", "blades": False}})
    )
    mower.handle("events/json", json.dumps({"id": "1", "type": "STATE", "state": "IDLE", "t": 1}))
    mower.handle("params/json", json.dumps({"/ll/services/gps/datum_lat": 52.2, "/ll/services/gps/datum_long": 10.5}))
    # a text the integration has no entity for is fine, the battery voltage has to be a number
    mower.handle("sensors/om_charge_state/data", b"CC")
    mower.handle("sensors/om_v_battery/data", b"27.9")
    results = by_name(check_mqtt(mower))
    assert status(results, "sensors/+/data") == OK
    mower.handle("sensors/om_v_battery/data", b"n/a")
    assert status(by_name(check_mqtt(mower)), "sensors/+/data") == DIFFERENT
    assert status(results, "robot_state/json") == OK
    assert status(results, "available") == OK
    assert status(results, "actions/json") == OK
    # the simulator's OpenMower doesn't have reset_job and skip_path yet
    assert status(results, "action mower_logic:idle/reset_job") == SKIPPED
    assert status(results, "position/json") == OK
    assert status(results, "events/json") == OK
    assert status(results, "map/json") == OK
    assert status(results, "params datum") == OK
    assert status(results, "params max_position_accuracy") == SKIPPED
    assert status(results, "sensor_infos/json") == SKIPPED
    assert all(r.point.startswith("3.7 mqtt ") for rs in results.values() for r in rs)
    assert not [r for rs in results.values() for r in rs if r.status in (MISSING, DIFFERENT)]


def test_what_the_integration_would_not_understand() -> None:
    state = {**{k: v for k, v in ROBOT_STATE.items() if k != "pose"}, "current_area": "front"}
    mower = listening(robot_state__json=state, actions__json=ACTIONS[:1])
    mower.handle("events/json", json.dumps([{"type": "AREA", "area_name": "Front"}, {"type": "NEW_THING"}]))
    mower.handle("map/json", json.dumps({"areas": [{"id": "a", "properties": {"type": "mow"}, "outline": [[0, 0]]}]}))
    results = by_name(check_mqtt(mower))
    assert [r.status for r in results["robot_state/json"]] == [MISSING, DIFFERENT]
    assert results["robot_state/json"][0].detail == "pose"
    assert results["robot_state/json"][1].detail == "current_area"
    assert status(results, "actions/json") == MISSING
    assert status(results, "events/json") == DIFFERENT
    assert status(results, "map/json") == DIFFERENT
    assert status(results, "position/json") == SKIPPED


def test_types_it_lets_go_are_no_break() -> None:
    mower = listening(robot_state__json=ROBOT_STATE)
    mower.handle("events/json", json.dumps({"id": "1", "type": "NEW_THING", "t": 1}))
    results = by_name(check_mqtt(mower))
    assert status(results, "events/json") == OK
    assert "let go: NEW_THING" in results["events/json"][0].detail


def test_nothing_came() -> None:
    results = by_name(check_mqtt(listening()))
    assert status(results, "robot_state/json") == MISSING
    assert status(results, "actions/json") == MISSING
    assert status(results, "events/json") == SKIPPED


async def test_rpc_only_reads() -> None:
    mower = listening(robot_state__json=ROBOT_STATE, map__json=MAP)
    mower.handle(
        "position/json", json.dumps({"x": 1, "y": 2, "heading": 0, "attributes": {"job_id": "j", "blades": True}})
    )
    answers = {
        **PLANNER_ANSWERS,
        "rpc.methods": [*PLANNER_ANSWERS["rpc.methods"], "events.history.list", "position.history", "planner.log"],
        "events.history.list": ["20261027", "20261028"],
        "position.history": {"segments": [{"attributes": {"blades": True}, "points": [[0, 0], [1, 1]]}], "buffer": []},
        "planner.log": {
            "lines": [
                {"t": 1, "level": "INFO", "msg": "MowBite Planner: area front takes about 49 min"},
                {"t": 2, "level": "INFO", "msg": "MowBite Planner: area front, the leftovers: 1 pass"},
            ]
        },
    }
    rpc = FakeRpc(answers)
    mower.async_rpc = rpc
    results = by_name(await check_rpc(mower, plan=True))
    assert {method for method, _ in rpc.calls} <= READING
    # the planner plans itself: its plan, never mowing.plan
    assert "mowing.plan" not in [method for method, _ in rpc.calls]
    assert status(results, "planner.plan") == OK
    assert status(results, "position.history") == OK
    assert results["position.history"][0].detail == "2 points"
    assert status(results, "planner.log") == OK
    # one the mower doesn't offer is skipped, not missing
    assert status(results, "logs.recent") == SKIPPED
    assert not [r for rs in results.values() for r in rs if r.status in (MISSING, DIFFERENT)]


async def test_no_plan_without_asking_for_it() -> None:
    mower = listening(robot_state__json=ROBOT_STATE, map__json=MAP)
    rpc = FakeRpc(PLANNER_ANSWERS)
    mower.async_rpc = rpc
    results = by_name(await check_rpc(mower))
    assert status(results, "planner.plan") == SKIPPED
    assert "planner.plan" not in [method for method, _ in rpc.calls]


async def test_a_leftovers_line_it_would_miss() -> None:
    mower = listening(robot_state__json=ROBOT_STATE)
    rpc = FakeRpc(
        {
            "rpc.methods": ["planner.log"],
            "planner.log": {"lines": [{"t": 1, "msg": "MowBite Planner: area front leftovers"}]},
        }
    )
    mower.async_rpc = rpc
    results = by_name(await check_rpc(mower))
    assert status(results, "planner.log") == DIFFERENT


async def test_app() -> None:
    pages = {
        "/cgi-bin/settings": (200, json.dumps({"colors": {}, "dashboard": {"map": "auto"}})),
        "/version.json": (200, json.dumps({"version": "1.4.0", "art": 3, "level": 4})),
        "/cgi-bin/system": (200, "wifi_signal -61\nremote 0\n"),
        "/cgi-bin/battery?level": (200, "1000 990 87 volt\n"),
        "/cgi-bin/battery": (200, ""),
        "/cgi-bin/stats": (200, "total 3600 100 20 3\n"),
        "/cgi-bin/schedule": (200, "enabled 1\nplan 1,3,5 09:00\n"),
        "/cgi-bin/schedule?log": (404, ""),
        "/mowbite-art.js": (200, "export const api = 3;"),
    }
    asked: list[str] = []

    async def get(path: str) -> tuple[int, str]:
        asked.append(path)
        return pages.get(path, (404, ""))

    results = by_name(await check_app(get))
    assert results["/cgi-bin/battery?level"][0].detail == "87 %"
    assert results["/cgi-bin/schedule"][0].detail == "on, 1 plans"
    assert status(results, "/cgi-bin/schedule?log") == SKIPPED
    assert not [r for rs in results.values() for r in rs if r.status in (MISSING, DIFFERENT)]
    assert set(asked) == set(pages)

    pages["/cgi-bin/stats"] = (200, "garbage\n")
    pages["/version.json"] = (500, "")
    results = by_name(await check_app(get))
    assert status(results, "/cgi-bin/stats") == DIFFERENT
    assert status(results, "/version.json") == MISSING


def by_point(results: list[Result]) -> dict[str, Result]:
    return {r.point: r for r in results}


OS_EVENT = {"t": 1.0, "severity": "warning", "resume": "user", "x": 0.0, "y": 0.0}


def test_events_of_3_1a() -> None:
    events = [
        {
            **OS_EVENT,
            "id": "1",
            "type": "MOWING_REFUSED",
            "reason": "BATTERY_LOW",
            "battery_voltage": 20.6,
            "limit": 21.0,
        },
        {**OS_EVENT, "id": "2", "type": "STATE", "state": "PAUSED", "reason": "POSE_LOST", "resume": "auto"},
        {**OS_EVENT, "id": "3", "type": "EMERGENCY", "emergency": True, "reason": 5, "severity": "error"},
        {**OS_EVENT, "id": "4", "type": "POSITION_JUMP", "reason": "GAP", "distance": 0.84, "resume": "auto"},
        # the same one from the history once more, and OpenMower's pause without a reason
        {
            **OS_EVENT,
            "id": "1",
            "type": "MOWING_REFUSED",
            "reason": "BATTERY_LOW",
            "battery_voltage": 20.6,
            "limit": 21.0,
        },
        {"id": "5", "t": 2.0, "type": "STATE", "state": "PAUSED"},
    ]
    results = by_point(check_events(events, "mowbite-os", {"emergency": 1, "emergency_reason": 5}))
    assert results["3.1a MOWING_REFUSED"].status == OK
    assert results["3.1a MOWING_REFUSED"].detail.startswith("1x, reason BATTERY_LOW")
    assert "Mowing not started" in results["3.1a MOWING_REFUSED"].detail
    assert results["3.1a STATE PAUSED"].status == OK
    assert results["3.1a EMERGENCY"].status == OK
    assert results["3.1a POSITION_JUMP"].status == OK
    assert results["3.1a robot_state emergency_reason"].status == OK
    # what didn't come is skipped
    assert results["3.1a RECORDING_REFUSED"].status == SKIPPED
    assert results["3.1a DRIVE end"].status == SKIPPED


def test_events_that_break_3_1a() -> None:
    events = [
        # its numbers missing, a name 3.1a doesn't have, free text, no severity
        {**OS_EVENT, "id": "1", "type": "MOWING_REFUSED", "reason": "BATTERY_LOW"},
        {**OS_EVENT, "id": "2", "type": "POSITION_JUMP", "reason": "TELEPORT"},
        {**OS_EVENT, "id": "3", "type": "AREA_SKIPPED", "reason": "skipped by the app"},
        {"id": "4", "t": 1.0, "type": "RECORDING_REFUSED", "reason": "RING_FEW_POINTS", "points": "2", "limit": 3},
        {**OS_EVENT, "id": "5", "type": "EMERGENCY", "emergency": True, "reason": [2]},
    ]
    results = by_point(check_events(events, "mowbite-os", {"emergency": 0}))
    assert results["3.1a MOWING_REFUSED"].status == MISSING
    assert "battery_voltage, limit" in results["3.1a MOWING_REFUSED"].detail
    assert results["3.1a POSITION_JUMP"].status == DIFFERENT
    assert "TELEPORT not in 3.1a" in results["3.1a POSITION_JUMP"].detail
    assert results["3.1a AREA_SKIPPED"].status == DIFFERENT
    assert results["3.1a RECORDING_REFUSED"].status == DIFFERENT
    assert "points not a number" in results["3.1a RECORDING_REFUSED"].detail
    assert results["3.1a EMERGENCY"].status == DIFFERENT
    assert results["3.1a robot_state emergency_reason"].status == MISSING


def test_events_on_openmower() -> None:
    """OpenMower has no severity or resume and no emergency_reason in robot_state, that's no break there."""
    events = [{"id": "1", "t": 1.0, "type": "EMERGENCY", "emergency": True, "reason": "9"}]
    results = by_point(check_events(events, "openmower", {"emergency": 1}))
    assert results["3.1a EMERGENCY"].status == OK
    assert results["3.1a robot_state emergency_reason"].status == SKIPPED
    assert results["3.1a MOWING_REFUSED"].status == SKIPPED


async def test_the_alarm_without_its_position() -> None:
    mower = listening(robot_state__json=ROBOT_STATE)
    taken = {"state": "taken", "since": 1, "reason": "FAR_FROM_DOCK", "distance": 42.0, "limit": 30}
    rpc = FakeRpc({"rpc.methods": ["alarm.get"], "alarm.get": {**taken, "position": {"lat": 52.26, "lon": 10.52}}})
    mower.async_rpc = rpc
    results = by_name(await check_rpc(mower))
    assert {method for method, _ in rpc.calls} <= READING
    assert (status(results, "alarm.get"), results["alarm.get"][0].detail) == (OK, "taken")
    rpc.answers["alarm.get"] = {"state": "stolen"}
    assert status(by_name(await check_rpc(mower)), "alarm.get") == DIFFERENT
