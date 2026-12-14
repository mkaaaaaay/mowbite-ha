"""Checks a running mower against what the integration reads from it, without changing anything on it.

Connects to the mower's MQTT broker the way the integration does (its own Mower class, so its own parsing), listens a
while, asks the rpcs that only read and, with --app-url, reads the MowBite app's endpoints. Nothing goes out that
changes anything: no action, no planner.leftovers arm, no setting, no POST.

    python scripts/contract_check.py --target openmower|mowbite-os --host 192.168.1.50 [--port 1883] [--user om]
        [--pass ...] [--prefix openmower] [--app-url http://192.168.1.50:8082] [--seconds 20] [--plan] [--text]

The password comes from --pass or MOWBITE_MQTT_PASSWORD. It needs what the tests need (requirements_test.txt), e.g.
run from the repository in an image that has them:

    docker run --rm --network host -v "$PWD":/src:ro -w /src <image> python scripts/contract_check.py --host ...

Prints JSON: each point with ok, missing, different or skipped and an example or the reason, then a summary.
Exit code: 0 nothing missing or different, 1 something is, 2 no mower there (or a wrong call).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import inspect
import json
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from custom_components.mowbite import events as events_module
from custom_components.mowbite import reasons as reasons_module
from custom_components.mowbite.app import (
    ANSWER_MAX,
    ART_PATH,
    BATTERY_LEVEL_FROM,
    BATTERY_LEVEL_PATH,
    BATTERY_PATH,
    KEYS,
    SCHEDULE_LOG_PATH,
    SCHEDULE_PATH,
    SETTINGS_PATH,
    STATS_PATH,
    SYSTEM_PATH,
    VERSION_PATH,
    parse_battery,
    parse_battery_level,
    parse_schedule,
    parse_schedule_log,
    parse_stats,
    parse_system,
)
from custom_components.mowbite.binary_sensor import ALARM_GET, ALARMS
from custom_components.mowbite.events import Texts, interpret
from custom_components.mowbite.mower import (
    ACTION_CONTINUE,
    ACTION_HOME,
    ACTION_PAUSE,
    ACTION_RESET_EMERGENCY,
    ACTION_RESET_JOB,
    ACTION_SKIP_AREA,
    ACTION_SKIP_PATH,
    ACTION_START,
    CannotConnect,
    InvalidAuth,
    Mower,
    NoMower,
    RpcError,
    _history,
    _json,
    async_probe,
)
from custom_components.mowbite.number import NUMBERS
from custom_components.mowbite.planning import (
    DRIVE,
    HISTORY,
    HISTORY_LIST,
    LEFTOVERS,
    LEFTOVERS_LINE,
    LOG,
    PLAN,
    PLANNER_PLAN,
    SETTINGS,
    _leftover_paths,
    is_active,
    mow_areas,
    trim_plan,
)
from custom_components.mowbite.select import SELECTS
from custom_components.mowbite.sensor import TOPIC_SENSORS
from custom_components.mowbite.switch import PLANNER_SWITCHES
from custom_components.mowbite.websocket import planner_sizes

OK = "ok"
MISSING = "missing"
DIFFERENT = "different"
SKIPPED = "skipped"

TARGETS = ("openmower", "mowbite-os")
# the integration's contract in the masterplan the points are numbered by
SECTION = "3.7"

NUMBER = (int, float)

# robot_state: what the integration reads of it, the pose's too
STATE_FIELDS = {
    "current_state": str,
    "battery_percentage": NUMBER,
    "emergency": NUMBER,
    "is_charging": NUMBER,
    "gps_percentage": NUMBER,
    "rain_detected": NUMBER,
    "current_area": int,
    "current_path": int,
    "current_path_index": int,
}
POSE_FIELDS = ("x", "y", "heading", "pos_accuracy")

# the sensors/<id>/data the integration has an entity for
READ_SENSORS = {d.sensor_id for d in TOPIC_SENSORS if d.sensor_id}

# the card's buttons, the last two only on newer OpenMower
ACTIONS_NEEDED = (ACTION_START, ACTION_PAUSE, ACTION_CONTINUE, ACTION_HOME, ACTION_SKIP_AREA, ACTION_RESET_EMERGENCY)
ACTIONS_NEWER = (ACTION_RESET_JOB, ACTION_SKIP_PATH)

# the event types the integration tells apart: STATE (the mower keeps it) and the ones events.interpret knows
EVENT_TYPES = {"STATE", *re.findall(r'case "([A-Z_]+)"', inspect.getsource(events_module.interpret))}

# rpcs only the card asks (the app's dashboard logic in mowbite-app.js)
POSITION_HISTORY_LIST = "position.history.list"
LOGS = "logs.recent"
POSITION_HISTORY = "position.history"

# a plan may have to be planned first, the integration gives it as long
PLAN_TIMEOUT = 120
RPC_TIMEOUT = 20


@dataclass
class Result:
    point: str
    status: str
    detail: str = ""


def _point(part: str, name: str) -> str:
    return f"{SECTION} {part} {name}"


class Listening(Mower):
    """The integration's Mower, noting how often each topic came and the last payload of each, every event."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.count: dict[str, int] = {}
        self.last: dict[str, Any] = {}
        self.raw_events: list[Any] = []

    def handle(self, topic: str, payload: bytes | bytearray | str) -> None:
        if topic.startswith(self._prefix):
            name = topic[len(self._prefix) :]
            if name.startswith("sensors/") and name.endswith("/data"):
                name = "sensors/+/data"
            self.count[name] = self.count.get(name, 0) + 1
            data = _json(payload)
            self.last[name] = data
            if name == "events/json":
                self.raw_events.extend(data if isinstance(data, list) else [data])
        super().handle(topic, payload)


def _fields(data: dict[str, Any], fields: dict[str, Any], prefix: str = "") -> tuple[list[str], list[str]]:
    """The fields not there, and the ones there of another kind."""
    absent = [prefix + k for k in fields if k not in data]
    other = [prefix + k for k, kind in fields.items() if k in data and not isinstance(data[k], kind)]
    return absent, other


def check_mqtt(mower: Listening) -> list[Result]:
    """What came on the topics the integration subscribes to, after a while of listening."""
    out: list[Result] = []

    def add(name: str, status: str, detail: str = "") -> None:
        out.append(Result(_point("mqtt", name), status, detail))

    # robot_state and actions are OpenMower's own, everything else may not be there on an older one
    state = mower.state
    if not mower.count.get("robot_state/json"):
        add("robot_state/json", MISSING, "nothing came")
    elif state is None:
        add("robot_state/json", DIFFERENT, "not a json object")
    else:
        pose = state.get("pose")
        absent, other = _fields(state, STATE_FIELDS)
        if isinstance(pose, dict):
            pose_absent, pose_other = _fields(pose, dict.fromkeys(POSE_FIELDS, NUMBER), "pose.")
            absent += pose_absent
            other += pose_other
        else:
            absent.append("pose")
        if absent:
            add("robot_state/json", MISSING, ", ".join(absent))
        if other:
            add("robot_state/json", DIFFERENT, ", ".join(other))
        if not absent and not other:
            add("robot_state/json", OK, f"current_state {state['current_state']}, {mower.count['robot_state/json']}x")
        add("available", OK if mower.available else MISSING, "" if mower.available else "robot_state stopped coming")

    if mower.actions is None:
        add("actions/json", MISSING if not mower.count.get("actions/json") else DIFFERENT, "no list of actions")
    else:
        needed = [a for a in ACTIONS_NEEDED if a not in mower.actions]
        newer = [a for a in ACTIONS_NEWER if a not in mower.actions]
        add("actions/json", MISSING if needed else OK, ", ".join(needed) or f"{len(mower.actions)} actions")
        for action in ACTIONS_NEWER:
            add(f"action {action}", SKIPPED if action in newer else OK, "older OpenMower" if action in newer else "")

    if not mower.count.get("sensor_infos/json"):
        add("sensor_infos/json", SKIPPED, "nothing came, no sensor entities")
    else:
        add("sensor_infos/json", OK if mower.sensor_infos else DIFFERENT, f"{len(mower.sensor_infos)} sensors")
    if not mower.sensors:
        add("sensors/+/data", SKIPPED, "nothing came")
    else:
        # the ones the integration has a sensor entity for have to be numbers, others may be text (om_charge_state)
        texts = sorted(k for k in READ_SENSORS if k in mower.sensors and not isinstance(mower.sensors[k], float))
        add(
            "sensors/+/data",
            DIFFERENT if texts else OK,
            f"not numbers: {texts}" if texts else f"{len(mower.sensors)} sensors",
        )

    # events only come when something happens. types it doesn't know it lets go, that's no break
    if not mower.raw_events:
        add("events/json", SKIPPED, "no event while listening")
    else:
        events = [e for e in mower.raw_events if isinstance(e, dict) and isinstance(e.get("type"), str)]
        areas = [e for e in events if e["type"] == "AREA"]
        area_bad = [e for e in areas if not all(isinstance(e.get(k), str) for k in ("area_id", "job_id"))]
        unknown = sorted({e["type"] for e in events} - EVENT_TYPES)
        if len(events) < len(mower.raw_events) or area_bad:
            add(
                "events/json",
                DIFFERENT,
                f"{len(mower.raw_events) - len(events)} without a type, {len(area_bad)} AREA without area_id/job_id",
            )
        else:
            add("events/json", OK, f"{len(events)} events" + (f", let go: {', '.join(unknown)}" if unknown else ""))

    raw = mower.last.get("position/json")
    if not mower.count.get("position/json"):
        add("position/json", SKIPPED, "nothing came, no position on the map, no track")
    elif mower.position is None or not isinstance(raw, dict):
        add("position/json", DIFFERENT, "no number x")
    else:
        attributes = raw.get("attributes") if isinstance(raw.get("attributes"), dict) else {}
        absent = [k for k in ("y", "heading") if not isinstance(raw.get(k), NUMBER)]
        absent += [f"attributes.{k}" for k in ("job_id", "blades") if k not in attributes]
        add(
            "position/json",
            MISSING if absent else OK,
            ", ".join(absent) or f"x {raw['x']}, {mower.count['position/json']}x",
        )

    if not mower.count.get("map/json"):
        add("map/json", SKIPPED, "nothing came, the card has no map")
    elif mower.map is None:
        add("map/json", DIFFERENT, "no areas list")
    else:
        problems = []
        for area in mower.map["areas"]:
            if not isinstance(area, dict) or not isinstance(area.get("id"), str):
                problems.append("an area without an id")
                continue
            if not isinstance((area.get("properties") or {}).get("type"), str):
                problems.append(f"{area['id']}: no properties.type")
            outline = area.get("outline") or []
            points = all(
                isinstance(p, dict) and isinstance(p.get("x"), NUMBER) and isinstance(p.get("y"), NUMBER)
                for p in outline
            )
            if not outline or not points:
                problems.append(f"{area['id']}: outline not x/y points")
        for dock in mower.map.get("docking_stations") or []:
            position = dock.get("position") if isinstance(dock, dict) else None
            if not isinstance(position, dict) or not isinstance(position.get("x"), NUMBER):
                problems.append("a docking station without position.x/y")
        mow = mow_areas(mower.map)
        add(
            "map/json",
            DIFFERENT if problems else OK,
            "; ".join(problems) or f"{len(mower.map['areas'])} areas, {len(mow)} to mow",
        )

    if not mower.count.get("params/json"):
        add("params/json", SKIPPED, "nothing came, no sun times and no position accuracy limit")
    else:
        add(
            "params datum",
            OK if mower.datum else SKIPPED,
            str(mower.datum) if mower.datum else "no datum_lat/datum_long",
        )
        accuracy = mower.max_position_accuracy
        add(
            "params max_position_accuracy",
            OK if accuracy is not None else SKIPPED,
            str(accuracy) if accuracy is not None else "not there",
        )
    return out


async def check_rpc(mower: Mower, plan: bool = False, history: list[Any] | None = None) -> list[Result]:
    """The rpcs the integration and the card ask, only the ones that read. One the mower doesn't offer is skipped.
    Today's events from events.history go into history, for the events' check"""
    out: list[Result] = []

    def add(name: str, status: str, detail: str = "") -> None:
        out.append(Result(_point("rpc", name), status, detail))

    async def ask(method: str, params: Any = None, timeout: float = RPC_TIMEOUT) -> tuple[bool, Any]:
        try:
            return True, await mower.async_rpc(method, params, timeout)
        except RpcError as err:
            add(method, SKIPPED if err.code == -32601 else DIFFERENT, f"error {err.code}: {err}")
        except TimeoutError:
            add(method, MISSING, f"no answer in {timeout:.0f} s")
        except CannotConnect:
            add(method, MISSING, "not connected")
        return False, None

    try:
        methods = await mower.async_rpc("rpc.methods", None, RPC_TIMEOUT)
    except (RpcError, TimeoutError, CannotConnect) as err:
        add(
            "rpc.methods",
            SKIPPED,
            f"no rpc on this mower ({type(err).__name__}), the plan, history and planner stay away",
        )
        return out
    if not isinstance(methods, list):
        add("rpc.methods", DIFFERENT, "not a list")
        return out
    have = {m for m in methods if isinstance(m, str)}
    add("rpc.methods", OK, f"{len(have)} methods")

    def offered(method: str) -> bool:
        if method in have:
            return True
        add(method, SKIPPED, "not in rpc.methods")
        return False

    if offered(HISTORY_LIST):
        done, days = await ask(HISTORY_LIST)
        if done:
            good = isinstance(days, list) and all(isinstance(d, str) and re.fullmatch(r"\d{8}", d) for d in days)
            add(
                HISTORY_LIST,
                OK if good else DIFFERENT,
                (days[-1] if days else "no days") if good else "not a list of YYYYMMDD",
            )
    if offered(HISTORY):
        done, events = await ask(HISTORY, {"date": datetime.now().strftime("%Y%m%d")})
        if done:
            good = isinstance(events, list) and all(
                isinstance(e, dict) and isinstance(e.get("type"), str) for e in events
            )
            add(
                HISTORY,
                OK if good else DIFFERENT,
                f"{len(events)} events today" if good else "not a list of events with a type",
            )
            if good and history is not None:
                history.extend(events)
    if offered(POSITION_HISTORY_LIST):
        done, jobs = await ask(POSITION_HISTORY_LIST)
        if done:
            add(POSITION_HISTORY_LIST, OK if isinstance(jobs, (list, dict)) else DIFFERENT, type(jobs).__name__)
    if offered(POSITION_HISTORY):
        job_id = (mower.position or {}).get("job_id")
        if not job_id:
            add(POSITION_HISTORY, SKIPPED, "no job in position/json")
        else:
            done, result = await ask(POSITION_HISTORY, {"job_id": job_id})
            if done:
                good = isinstance(result, dict) and isinstance(result.get("segments"), list)
                add(
                    POSITION_HISTORY,
                    OK if good else DIFFERENT,
                    f"{len(_history(result))} points" if good else "no segments list",
                )
    if offered(LOGS):
        done, lines = await ask(LOGS, {"limit": 50})
        if done:
            good = isinstance(lines, list) and all(
                isinstance(e, dict) and isinstance(e.get("t"), NUMBER) and "msg" in e for e in lines
            )
            add(LOGS, OK if good else DIFFERENT, f"{len(lines)} lines" if good else "not a list of {t, level, msg}")
    if offered(ALARM_GET):
        # only the state goes out here, never where the mower is
        done, alarm = await ask(ALARM_GET, {})
        if done:
            good = isinstance(alarm, dict) and alarm.get("state") in ("none", *ALARMS)
            add(ALARM_GET, OK if good else DIFFERENT, alarm["state"] if good else "no state none, moved or taken")

    # the planner
    mode = None
    if offered(SETTINGS):
        done, result = await ask(SETTINGS, {})
        if done:
            settings = result.get("settings") if isinstance(result, dict) else None
            if not isinstance(settings, dict):
                add(SETTINGS, DIFFERENT, "no settings object")
            else:
                mode = (settings.get("planner") or {}).get("value")
                absent = [k for k in [*SELECTS, *PLANNER_SWITCHES, *(n.key for n in NUMBERS)] if k not in settings]
                sizes = "with the mower's sizes" if planner_sizes(settings) else "without the mower's sizes"
                add(SETTINGS, OK, f"planner {mode}, {sizes}")
                # a setting this planner doesn't have keeps its entity away, like a method it doesn't offer
                if absent:
                    add(f"{SETTINGS} settings", SKIPPED, "not there: " + ", ".join(absent))
    # with the planner planning itself never mowing.plan, it would count as mower_logic fetching its plan
    method = PLANNER_PLAN if PLANNER_PLAN in have and mode != "slic3r" else PLAN if PLAN in have else None
    if method is None:
        add("plan", SKIPPED, "neither planner.plan nor mowing.plan in rpc.methods")
    elif not plan:
        add(method, SKIPPED, "only with --plan, it may have to be planned first")
    else:
        area = next((a for a in mow_areas(mower.map) if is_active(a) and a.get("id")), None)
        if area is None:
            add(method, SKIPPED, "no active area to mow on the map")
        else:
            done, result = await ask(method, {"area_id": area["id"]}, PLAN_TIMEOUT)
            if done:
                trimmed = trim_plan(result)
                add(
                    method,
                    OK if trimmed else DIFFERENT,
                    f"{area['id']}: {len(trimmed['paths'])} paths" if trimmed else "no paths list",
                )
    for name in (LEFTOVERS, DRIVE):
        if offered(name):
            done, result = await ask(name, {})
            if done:
                areas = result.get("areas") if isinstance(result, dict) else None
                if not isinstance(areas, dict):
                    add(name, DIFFERENT, "no areas object")
                elif name == LEFTOVERS:
                    paths = sum(len(_leftover_paths(a.get("paths"))) for a in areas.values() if isinstance(a, dict))
                    add(name, OK, f"{len(areas)} areas, {paths} paths")
                else:
                    add(name, OK, f"{len(areas)} areas")
    if offered(LOG):
        done, result = await ask(LOG, {"since": time.time() - 86400, "limit": 200})
        if done:
            lines = result.get("lines") if isinstance(result, dict) else None
            if not isinstance(lines, list) or not all(isinstance(e, dict) and "msg" in e for e in lines):
                add(LOG, DIFFERENT, "no lines list of {t, msg}")
            else:
                # the planner logs more about an area ("... takes about 49 min"), only its leftovers lines count
                start = LEFTOVERS_LINE.split("{")[0]
                pattern = re.escape(LEFTOVERS_LINE).replace(re.escape("{area_id}"), r"[^,]+")
                messages = [str(e["msg"]) for e in lines]
                found = [m for m in messages if re.match(pattern, m)]
                odd = [m for m in messages if m.startswith(start) and "leftovers" in m and m not in found]
                if odd:
                    add(LOG, DIFFERENT, f"a leftovers line the integration doesn't read: {odd[0]!r}")
                else:
                    add(
                        LOG,
                        OK,
                        f"{len(lines)} lines, {len(found)} leftovers lines" + (f": {found[-1]!r}" if found else ""),
                    )
    return out


# MowBite OS's events with a fixed reason (masterplan 3.1a): each type's reason names
_REFUSED = [
    "BUSY",
    "EMERGENCY",
    "NO_SAFETY_MEASUREMENT",
    "ON_DOCK",
    "RAIN",
    "BATTERY_LOW",
    "NO_POSITION",
    "POSITION_ACCURACY",
    "NO_HEADING",
    "MAP_MISMATCH",
    "MAP_UNREADABLE",
    "MAP_UNKNOWN",
    "NO_MOWING_AREA",
    "PLANNER_MISSING",
    "FOLLOWER_MISSING",
    "STILL_STOPPING",
]
REASONS_31A = {
    "MOWING_REFUSED": set(_REFUSED),
    "STATE PAUSED": {
        "MANUAL",
        "EMERGENCY",
        "NO_POSITION",
        "POSE_LOST",
        "POSITION_ACCURACY",
        "HEADING",
        "CROSS_TRACK",
        "OUTSIDE",
        "TIMEOUT",
        "INVALID",
        "NOT_ALLOWED",
        "PLANNING_FAILED",
        "APPROACH_FAILED",
        "BLADE_REFUSED",
        "BLADE_SPINUP_FAILED",
        "NO_SAFETY_MEASUREMENT",
        "MAP_MISMATCH",
        "MAP_UNREADABLE",
    },
    "DRIVE_REFUSED": set(_REFUSED) - {"ON_DOCK", "RAIN"},
    "DRIVE end": {
        "DONE",
        "CANCELED",
        "INVALID",
        "NOT_ALLOWED",
        "EMERGENCY",
        "POSE_LOST",
        "POSITION_ACCURACY",
        "HEADING",
        "CROSS_TRACK",
        "OUTSIDE",
        "TIMEOUT",
        "STOPPED",
        "TRANSIT_FAILED",
        "FOLLOWER_REFUSED",
        "ALREADY_THERE",
        "PLANNER_TIMEOUT",
    },
    "RECORDING_REFUSED": {
        "MAP_MISMATCH",
        "MAP_UNREADABLE",
        "MAP_UNKNOWN",
        "STILL_SAVING",
        "NO_POSITION",
        "POSITION_ACCURACY",
        "RING_FEW_POINTS",
        "RING_CROSSES_ITSELF",
        "RING_TOO_SMALL",
        "NO_OUTLINE",
        "TOO_MANY_POINTS",
        "POINT_TOO_CLOSE",
        "DOCK_TOO_CLOSE",
        "SAVE_FAILED",
    },
    "POSITION_JUMP": {"OUTLIERS", "GAP"},
    "AREA_SKIPPED": {"MANUAL"},
}
# the fields a reason comes with (POSITION_ACCURACY's accuracy and limit only when the logic has them)
REASON_FIELDS = {
    "BUSY": ("state",),
    "BATTERY_LOW": ("battery_voltage", "limit"),
    "RING_FEW_POINTS": ("points", "limit"),
    "RING_TOO_SMALL": ("area", "limit"),
    "TOO_MANY_POINTS": ("limit",),
    "POINT_TOO_CLOSE": ("distance", "limit"),
    "DOCK_TOO_CLOSE": ("distance", "limit"),
    "SAVE_FAILED": ("code",),
    "GAP": ("distance",),
}
NUMBER_FIELDS = ("battery_voltage", "limit", "accuracy", "distance", "area", "points")
RESUMES = ("auto", "user")
# the emergency stop's bits OpenMower has (0-12), 13-15 only once a node of MowBite OS sets them
EMERGENCY_BITS = 16
# the ones Home Assistant shows as events of their own (DRIVE and RECORDING_REFUSED only the app)
SHOWN = ("MOWING_REFUSED", "STATE PAUSED", "POSITION_JUMP", "AREA_SKIPPED", "EMERGENCY")


def _kind(event: dict[str, Any]) -> str | None:
    """The 3.1a point an event belongs to, None for one that has none."""
    kind = event.get("type")
    if kind == "STATE":
        return "STATE PAUSED" if event.get("state") == "PAUSED" and event.get("reason") is not None else None
    if kind == "DRIVE":
        return "DRIVE end" if event.get("phase") == "end" else None
    return kind if kind in REASONS_31A or kind == "EMERGENCY" else None


def _event_problems(kind: str, event: dict[str, Any], on_os: bool) -> tuple[list[str], list[str]]:
    """What's missing and what's different in one event."""
    missing: list[str] = []
    different: list[str] = []
    if on_os:
        if event.get("severity") not in reasons_module.SEVERITIES:
            (different if "severity" in event else missing).append("severity")
        if event.get("resume") not in RESUMES:
            (different if "resume" in event else missing).append("resume")
    if kind == "EMERGENCY":
        code = event.get("reason")
        if not isinstance(event.get("emergency"), bool):
            different.append("emergency not true/false")
        if isinstance(code, str) and code.isdigit() and not on_os:
            code = int(code)
        if not isinstance(code, int) or isinstance(code, bool) or code < 0:
            different.append(f"reason {code!r} not the bits as a number")
        elif code >= 1 << EMERGENCY_BITS:
            different.append(f"reason {code} has bits above {EMERGENCY_BITS - 1}")
        return missing, different
    reason = event.get("reason")
    if kind == "DRIVE end" and reason is None and event.get("arrived") is True:
        return missing, different
    if not isinstance(reason, str) or not reason:
        missing.append("reason")
        return missing, different
    if reason not in REASONS_31A[kind]:
        different.append(f"reason {reason} not in 3.1a" if reason.isupper() else f"reason {reason!r} not a fixed name")
    for field in REASON_FIELDS.get(reason, ()):
        if event.get(field) is None:
            missing.append(field)
    if kind == "RECORDING_REFUSED" and not isinstance(event.get("action"), str):
        missing.append("action")
    for field in NUMBER_FIELDS:
        value = event.get(field)
        if value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            different.append(f"{field} not a number")
    return missing, different


def check_events(events: list[Any], target: str, state: dict[str, Any] | None) -> list[Result]:
    """The events with a reason that came while listening or are in today's history, one point per type of 3.1a:
    the reason one of its names, its numbers there, and Home Assistant telling it in words"""
    out: list[Result] = []
    on_os = target == "mowbite-os"
    texts = Texts("en")
    seen: dict[str, list[dict[str, Any]]] = {}
    ids: set[Any] = set()
    for event in events:
        if not isinstance(event, dict) or (event.get("id") is not None and event.get("id") in ids):
            continue
        ids.add(event.get("id"))
        if (kind := _kind(event)) is not None:
            seen.setdefault(kind, []).append(event)
    for kind in [*REASONS_31A, "EMERGENCY"]:
        point = f"3.1a {kind}"
        found = seen.get(kind)
        if not found:
            out.append(Result(point, SKIPPED, "none while listening or today"))
            continue
        missing: list[str] = []
        different: list[str] = []
        for event in found:
            m, d = _event_problems(kind, event, on_os)
            missing += [x for x in m if x not in missing]
            different += [x for x in d if x not in different]
        said = None
        if kind in SHOWN:
            # Home Assistant has to tell each of them, a gap in its words is a field it didn't get
            for event in found:
                if kind == "STATE PAUSED" and event.get("reason") == "EMERGENCY":
                    continue
                if kind == "EMERGENCY" and not event.get("emergency"):
                    continue
                told = interpret(event, None, texts)
                if told is None:
                    different.append(f"Home Assistant doesn't tell {event.get('reason')!r}")
                elif "?" in str(told[1].get("message")):
                    different.append(f"a gap in Home Assistant's words: {told[1]['message']!r}")
                else:
                    said = said or told[1].get("message")
        names = sorted({str(e.get("reason")) for e in found})
        detail = f"{len(found)}x, reason {', '.join(names)}"
        if different:
            out.append(Result(point, DIFFERENT, f"{detail}: {'; '.join(different)}"))
        elif missing:
            out.append(Result(point, MISSING, f"{detail}: {', '.join(missing)}"))
        else:
            out.append(Result(point, OK, f"{detail}" + (f", e.g. {said!r}" if said else "")))
    bits = (state or {}).get("emergency_reason")
    point = "3.1a robot_state emergency_reason"
    if bits is None:
        out.append(
            Result(
                point, MISSING if on_os else SKIPPED, "not in robot_state" + ("" if on_os else " (OpenMower has none)")
            )
        )
    elif not isinstance(bits, int) or isinstance(bits, bool):
        out.append(Result(point, DIFFERENT, f"{bits!r} not the bits as a number"))
    else:
        out.append(Result(point, OK, str(bits)))
    return out


Get = Callable[[str], Awaitable[tuple[int, str]]]


async def check_app(get: Get) -> list[Result]:
    """The MowBite app's endpoints the integration and the card read, GET only."""
    out: list[Result] = []

    def add(name: str, status: str, detail: str = "") -> None:
        out.append(Result(_point("app", name), status, detail))

    def answered(path: str, status: int) -> bool:
        if status == 200:
            return True
        add(
            path,
            SKIPPED if status == 404 else MISSING,
            "not there (older app)" if status == 404 else f"status {status}",
        )
        return False

    status, text = await get(SETTINGS_PATH)
    if answered(SETTINGS_PATH, status):
        settings = _json(text)
        if isinstance(settings, dict):
            add(SETTINGS_PATH, OK, f"{len([k for k in KEYS if k in settings])} of the {len(KEYS)} keys the card uses")
        else:
            add(SETTINGS_PATH, DIFFERENT, "not a json object")

    level = None
    art = None
    status, text = await get(VERSION_PATH)
    if answered(VERSION_PATH, status):
        info = _json(text)
        if not isinstance(info, dict) or not isinstance(info.get("version"), str):
            add(VERSION_PATH, DIFFERENT, "no version")
        else:
            level = info.get("level") if isinstance(info.get("level"), int) else None
            art = info.get("art") if isinstance(info.get("art"), int) else None
            add(VERSION_PATH, OK, f"{info['version']}, art {art}, level {level}")

    status, text = await get(SYSTEM_PATH)
    if answered(SYSTEM_PATH, status):
        system = parse_system(text)
        absent = [k for k in ("wifi_signal", "remote") if k not in system]
        add(SYSTEM_PATH, MISSING if absent else OK, ", ".join(absent) or f"wifi_signal {system['wifi_signal']}")

    if level is not None and level < BATTERY_LEVEL_FROM:
        add(BATTERY_LEVEL_PATH, SKIPPED, f"container level {level}, from {BATTERY_LEVEL_FROM} on")
    else:
        status, text = await get(BATTERY_LEVEL_PATH)
        if answered(BATTERY_LEVEL_PATH, status):
            words = text.split()
            value = parse_battery_level(text)
            # "<now>" alone (none yet) and "<now> <t> - off" are answers too, only without a level
            good = value is not None or (bool(words) and _is_number(words[0]) and (len(words) == 1 or len(words) >= 3))
            add(
                BATTERY_LEVEL_PATH,
                OK if good else DIFFERENT,
                f"{value} %" if value is not None else repr(text.strip()[:40]),
            )

    for path, parse, read in (
        (BATTERY_PATH, lambda t: parse_battery(t, time.time()), lambda p: f"longest run {p['blade_minutes']} min"),
        (STATS_PATH, parse_stats, lambda p: "with totals" if p["total"] else "no total line"),
        (SCHEDULE_PATH, parse_schedule, lambda p: f"{'on' if p['enabled'] else 'off'}, {p['plans']} plans"),
        (SCHEDULE_LOG_PATH, parse_schedule_log, lambda p: f"last start {p['started']}"),
    ):
        status, text = await get(path)
        if answered(path, status):
            parsed = parse(text)
            bad = path == STATS_PATH and bool(text.strip()) and parsed["total"] is None
            add(path, DIFFERENT if bad else OK, read(parsed))

    if art is None:
        add(ART_PATH, SKIPPED, "version.json has no art")
    else:
        status, text = await get(ART_PATH)
        if answered(ART_PATH, status):
            add(ART_PATH, OK if 0 < len(text) <= ANSWER_MAX else DIFFERENT, f"{len(text)} bytes")
    return out


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def summary(results: list[Result]) -> dict[str, int]:
    return {status: sum(r.status == status for r in results) for status in (OK, MISSING, DIFFERENT, SKIPPED)}


async def run(args: argparse.Namespace) -> tuple[int, list[Result]]:
    password = args.password or os.environ.get("MOWBITE_MQTT_PASSWORD")
    connect = _point("mqtt", "connect")
    # Home Assistant's words for the events as it would bundle them
    reasons_module.load_bundled()
    try:
        await async_probe(args.host, args.port, args.user, password, args.prefix)
    except InvalidAuth:
        return 2, [Result(connect, MISSING, "login turned down")]
    except CannotConnect:
        return 2, [Result(connect, MISSING, f"no broker at {args.host}:{args.port}")]
    except NoMower:
        return 2, [Result(connect, MISSING, f"no robot_state behind prefix {args.prefix!r}")]
    results = [Result(connect, OK, f"{args.host}:{args.port}")]
    mower = Listening(args.host, args.port, args.user, password, args.prefix)
    task = asyncio.create_task(mower.run())
    try:
        async with asyncio.timeout(15):
            while not mower.connected:
                await asyncio.sleep(0.1)
        await asyncio.sleep(args.seconds)
        results += check_mqtt(mower)
        history: list[Any] = []
        results += await check_rpc(mower, args.plan, history)
        results += check_events([*mower.raw_events, *history], args.target, mower.state)
    except TimeoutError:
        return 2, [*results, Result(connect, MISSING, "connected once, then not again")]
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    if args.app_url:
        import aiohttp

        async with aiohttp.ClientSession() as session:

            async def get(path: str) -> tuple[int, str]:
                try:
                    async with session.get(
                        args.app_url.rstrip("/") + path, timeout=aiohttp.ClientTimeout(total=15)
                    ) as response:
                        return response.status, await response.text()
                except (aiohttp.ClientError, TimeoutError):
                    return 0, ""

            results += await check_app(get)
    else:
        results.append(Result(_point("app", "*"), SKIPPED, "no --app-url"))
    return (1 if any(r.status in (MISSING, DIFFERENT) for r in results) else 0), results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--user")
    parser.add_argument(
        "--pass", dest="password", help="better MOWBITE_MQTT_PASSWORD, it stays out of the shell's history"
    )
    parser.add_argument("--prefix", default="")
    parser.add_argument("--app-url", help="the MowBite app, e.g. http://mower:8082")
    parser.add_argument("--seconds", type=float, default=20, help="how long to listen")
    parser.add_argument("--plan", action="store_true", help="also ask one area's plan")
    parser.add_argument("--text", action="store_true", help="a table instead of JSON")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    code, results = asyncio.run(run(args))
    if args.text:
        for r in results:
            print(f"{r.status:9}  {r.point:40}  {r.detail}")
        print(summary(results))
    else:
        out = {"part": "mowbite-ha", "target": args.target, "code": code}
        print(json.dumps({**out, "results": [asdict(r) for r in results], "summary": summary(results)}, indent=1))
    sys.exit(code)


if __name__ == "__main__":
    main()
