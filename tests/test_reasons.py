"""MowBite OS's reasons in words (reasons.json), and the events the event entity fires from them."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mowbite import reasons as reasons_module
from custom_components.mowbite.events import EVENT_TYPES, EventReader, Texts, interpret
from custom_components.mowbite.mower import Mower
from custom_components.mowbite.reasons import Reasons, fill

from .conftest import ROBOT_STATE, send
from .test_init import _fired

# the app's example of the file (by hand, not built), with every kind of rule in it once
SAMPLE = Path(__file__).parent / "fixtures" / "reasons.json"


def sample() -> Reasons:
    return Reasons.load(SAMPLE)


def refused(**fields: object) -> dict[str, object]:
    return {"id": "1", "t": 1.0, "type": "MOWING_REFUSED", "severity": "warning", "resume": "user", **fields}


def test_fill() -> None:
    assert fill("{v:1} V, {n} points", {"v": 20.64, "n": 7}, "en") == "20.6 V, 7 points"
    assert fill("{v:1} V", {"v": 20.64}, "de") == "20,6 V"
    assert fill("{v:2} m, {w}", {"v": None}, "en") == "? m, ?"
    assert fill("{v:1}", {"v": float("nan")}, "en") == "?"
    assert fill("{state}", {"state": "MOWING"}, "de") == "MOWING"


def test_variants_first_that_holds() -> None:
    r = sample()
    battery = refused(reason="BATTERY_LOW", battery_voltage=20.6, limit=21.0)
    assert r.describe(battery, "en") == ("Mowing not started: battery low (20.6 V, at least 21.0 V needed)", "warning")
    assert r.describe(battery, "de")[0] == "Mähen nicht gestartet: Akku niedrig (20,6 V, mindestens 21,0 V nötig)"
    # present false, and a field the rule doesn't name
    assert r.describe(refused(reason="BATTERY_LOW", battery_voltage=20.6), "en")[0].endswith("battery low (20.6 V)")
    assert r.describe(refused(reason="POSITION_ACCURACY"), "en")[0].endswith("position not accurate enough")
    accuracy = refused(reason="POSITION_ACCURACY", accuracy=0.31, limit=0.2)
    assert r.describe(accuracy, "en")[0].endswith("position accurate to 0.31 m, 0.20 m or better needed")


def test_unless_wrapper_and_fallbacks() -> None:
    r = sample()
    ring = {"type": "MOWING_REFUSED", "reason": "RING_FEW_POINTS", "limit": 3, "points": 2}
    assert (
        r.reason_text("RING_FEW_POINTS", ring, "en")
        == "the line can't be closed: a line needs at least 3 points, it has 2"
    )
    closing = {**ring, "action": "stop_recording"}
    assert r.reason_text("RING_FEW_POINTS", closing, "en") == "a line needs at least 3 points, it has 2"
    # no variant holds: the event's message, without one the name readable
    assert r.reason_text("SAVE_FAILED", {"message": "disk full"}, "en") is None
    assert r.describe(refused(reason="SAVE_FAILED", message="disk full"), "en")[0] == "Mowing not started: disk full"
    assert r.describe(refused(reason="NEW_THING"), "en")[0] == "Mowing not started: new thing"
    # a join of its own
    failed = {"type": "DOCKING_FAILED", "reason": "dock_failed", "attempts": 3}
    assert r.describe(failed, "de") == ("Andocken nach 3 Versuchen fehlgeschlagen (kein Ladekontakt)", "error")


def test_with_reason_and_severity_per_variant() -> None:
    r = sample()
    manual = {"type": "STATE", "state": "PAUSED", "reason": "MANUAL"}
    assert r.describe(manual, "en") == ("Paused", "info")
    lost = {"type": "STATE", "state": "PAUSED", "reason": "POSE_LOST", "message": "Position lost"}
    assert r.describe(lost, "en") == ("Paused: Position lost", "warning")


def test_emergency_bits() -> None:
    r = sample()
    # stop button with the latch, the latch isn't told
    assert r.emergency_text(5, "en") == "stop button"
    # lifted on several sensors says more than lifted
    assert r.emergency_text(1 + 8 + 16, "de") == "angehoben (mehrere Sensoren)"
    # a bit without words comes readable, a code without known bits as the code
    assert r.emergency_text(1 + 32, "en") == "collision"
    assert r.describe({"type": "EMERGENCY", "emergency": True, "reason": 5}, "en") == (
        "Emergency stop: stop button",
        "error",
    )
    assert r.describe({"type": "EMERGENCY", "emergency": True, "reason": 1 << 14}, "de")[0] == "Notaus (Code 16384)"
    assert r.describe({"type": "EMERGENCY", "emergency": False, "reason": 0}, "en") == ("Emergency cleared", "info")


def test_without_the_file_or_another_schema(tmp_path: Path) -> None:
    assert not Reasons.load(tmp_path / "missing.json")
    other = tmp_path / "reasons.json"
    other.write_text(json.dumps({**json.loads(SAMPLE.read_text()), "schema": 2}))
    assert not Reasons.load(other)
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    assert not Reasons.load(broken)


def test_interpret_os_events() -> None:
    texts = Texts("de", sample())
    fired = interpret(refused(reason="BATTERY_LOW", battery_voltage=20.6, limit=21.0, x=1.0, job_id="j"), "IDLE", texts)
    assert fired == (
        "mowing_refused",
        {
            "severity": "warning",
            "message": "Mähen nicht gestartet: Akku niedrig (20,6 V, mindestens 21,0 V nötig)",
            "battery_voltage": 20.6,
            "limit": 21.0,
            "reason": "BATTERY_LOW",
            "resume": "user",
        },
    )
    jump = {"type": "POSITION_JUMP", "reason": "GAP", "distance": 0.84, "severity": "warning", "resume": "auto"}
    assert (
        interpret(jump, "MOWING", Texts("en", sample()))[1]["message"]
        == "Position jumped 0.84 m: back on GPS after a gap"
    )
    skipped = {"type": "AREA_SKIPPED", "reason": "MANUAL", "area_name": "Vorgarten", "message": "Skipped by the app"}
    event_type, attributes = interpret(skipped, "MOWING", Texts("en", sample()))
    assert event_type == "area_skipped" and attributes["area_name"] == "Vorgarten"
    # the event's severity goes first
    assert interpret(refused(reason="BUSY", severity="error"), "IDLE", texts)[1]["severity"] == "error"
    # OpenMower's own reasons from the file, its others as before
    retry = {"type": "DOCKING_RETRY", "reason": "dock_failed", "attempts": 2}
    assert interpret(retry, "DOCKING", texts)[1]["message"] == "Andock-Versuch 2 (kein Ladekontakt)"
    retry = {"type": "DOCKING_RETRY", "reason": "approach_failed", "attempts": 2}
    assert interpret(retry, "DOCKING", texts)[1]["message"] == "Andock-Versuch 2 (Anfahrt fehlgeschlagen)"


def test_interpret_without_the_file() -> None:
    texts = Texts("en", Reasons())
    message = "Battery 20.6 V is below 21.0 V"
    fired = interpret(refused(reason="BATTERY_LOW", battery_voltage=20.6, limit=21.0, message=message), "IDLE", texts)
    assert fired[1]["message"] == f"Mowing not started: {message}"
    assert interpret(refused(reason="NO_POSITION"), "IDLE", texts)[1]["message"] == "Mowing not started: no position"
    paused = {"type": "STATE", "state": "PAUSED", "reason": "MANUAL", "severity": "info"}
    assert interpret(paused, "MOWING", texts) == (
        "paused",
        {"severity": "info", "message": "Paused", "reason": "MANUAL"},
    )


def test_reader_fires_a_pause_with_a_reason() -> None:
    reader = EventReader()
    texts = Texts("en", sample())
    assert reader.read({"type": "STATE", "state": "MOWING"}, texts) is None
    lost = {
        "type": "STATE",
        "state": "PAUSED",
        "reason": "POSE_LOST",
        "message": "Position lost",
        "severity": "warning",
    }
    assert reader.read(lost, texts) == (
        "paused",
        {"severity": "warning", "message": "Paused: Position lost", "reason": "POSE_LOST"},
    )
    # an emergency stop's pause is the emergency stop's message, a pause without a reason (OpenMower) nothing
    assert reader.read({"type": "STATE", "state": "PAUSED", "reason": "EMERGENCY"}, texts) is None
    assert reader.read({"type": "STATE", "state": "PAUSED"}, texts) is None
    assert reader.state == "PAUSED"


def test_every_os_type_is_declared() -> None:
    assert {"mowing_refused", "paused", "position_jump"} <= set(EVENT_TYPES)


def test_the_bundled_file() -> None:
    """The app's own reasons.json (built by its npm run reasons): joins as {"en": ...}, de left out where
    it's the same as en, emergency_hide in the file, lists ending in a variant without when."""
    r = Reasons.load()
    events = json.loads(reasons_module.BUNDLED.read_text(encoding="utf-8"))["events"]
    for event_type in events:
        for lang in ("en", "de"):
            assert r.describe({"type": event_type}, lang) is not None, (event_type, lang)
    battery = refused(reason="BATTERY_LOW", battery_voltage=20.64, limit=21.0)
    assert r.describe(battery, "de") == (
        "Mähen nicht gestartet: Akku niedrig (20,6 V, mindestens 21,0 V nötig)",
        "warning",
    )
    ring = refused(reason="RING_FEW_POINTS", limit=3, points=2)
    assert r.describe(ring, "en")[0] == (
        "Mowing not started: a line needs at least 3 points, it has 2"
    )
    assert r.describe({**ring, "action": "stop_recording"}, "en")[0].endswith(
        ": a line needs at least 3 points, it has 2"
    )
    # a join of its own without de
    assert r.describe({"type": "UNDOCKING_FAILED", "reason": "no_gps"}, "de") == (
        "Abdocken fehlgeschlagen (kein GPS-Fix)",
        "error",
    )
    jump = {"type": "POSITION_JUMP", "reason": "GAP", "distance": 0.84}
    assert r.describe(jump, "de")[0] == "Position um 0,84 m gesprungen: wieder auf GPS nach einer Lücke"
    assert r.describe({"type": "STATE", "state": "PAUSED", "reason": "MANUAL"}, "de") == ("Pausiert", "info")
    assert r.describe({"type": "STATE", "state": "PAUSED", "reason": "POSE_LOST"}, "en")[0] == "Paused: position lost"
    # SAVE_FAILED by its code, an unknown code with the event's message, without one its last variant
    datum = refused(reason="SAVE_FAILED", code="DATUM")
    assert r.describe(datum, "en")[0].endswith(": saving failed: the map doesn't fit the reference point in use")
    assert r.describe(refused(reason="SAVE_FAILED", code="NEW", message="disk full"), "en")[0].endswith(": disk full")
    assert r.describe(refused(reason="SAVE_FAILED", code="NEW"), "de")[0] == (
        "Mähen nicht gestartet: Speichern fehlgeschlagen"
    )
    assert r.describe(refused(reason="NEW_THING"), "en")[0] == "Mowing not started: new thing"
    # the emergency stop's bits, what to leave out from the file
    assert r.emergency_text(5, "de") == "STOP-Taste"
    assert r.emergency_text(1 + 8 + 16, "en") == "lifted (several sensors)"
    assert r.emergency_text(1 + (1 << 24), "de") == "über das Netz gestoppt"
    # the theft alarm (os api 95): a limit given goes into the words
    far = {"type": "ALARM", "state": "taken", "reason": "FAR_FROM_DOCK", "distance": 42.0, "limit": 30}
    assert r.describe(far, "de") == ("Alarm: mehr als 30 m vom Dock weg, vielleicht weggetragen", "warning")
    assert r.describe({**far, "limit": None}, "en")[0] == "Alarm: far from the dock, maybe carried off"
    assert r.describe({"type": "ALARM", "state": "none", "reason": "CLEARED"}, "de") == ("Alarm aufgehoben", "info")
    assert r.describe({"type": "EMERGENCY", "emergency": True, "reason": 1 << 30}, "de")[0] == (
        "Notaus (Code 1073741824)"
    )


def test_interpret_with_the_bundled_file() -> None:
    texts = Texts("de", Reasons.load())
    retry = {"type": "DOCKING_RETRY", "reason": "dock_failed", "attempts": 2}
    assert interpret(retry, "DOCKING", texts)[1]["message"] == "Andock-Versuch 2 (kein Ladekontakt)"
    undocking = interpret({"type": "UNDOCKING_FAILED", "reason": "no_gps"}, "UNDOCKING", texts)
    assert undocking == (
        "undocking_failed",
        {"severity": "error", "message": "Abdocken fehlgeschlagen (kein GPS-Fix)", "reason": "no_gps"},
    )
    skipped = {"type": "AREA_SKIPPED", "reason": "MANUAL", "area_name": "Vorgarten"}
    assert interpret(skipped, "MOWING", texts)[1]["message"] == "Fläche „Vorgarten“ übersprungen"


async def test_emergency_stop_with_its_reasons(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    with patch.object(reasons_module, "_loaded", sample()):
        send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
        # OpenMower's EMERGENCY event with the bits comes a moment after robot_state
        send(mower, "events/json", {"id": "e1", "type": "EMERGENCY", "emergency": True, "reason": 9})
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await hass.async_block_till_done()
    state = hass.states.get("event.openmower_events")
    assert fired == ["emergency"]
    assert state.attributes["message"] == "Emergency stop: lifted"
    assert state.attributes["reason"] == 9
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 0})
    await hass.async_block_till_done()
    assert mower.emergency_event is None


async def test_emergency_reason_in_robot_state(hass: HomeAssistant, mower: Mower) -> None:
    """MowBite OS has the bits in robot_state as well."""
    fired = _fired(hass)
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1, "emergency_reason": 5})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert fired == ["emergency"]
    # the bundled reasons.json, the latch not told
    assert hass.states.get("event.openmower_events").attributes["message"] == "Emergency stop: stop button"


async def test_emergency_reason_without_the_file(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    with patch.object(reasons_module, "_loaded", Reasons()):
        send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1, "emergency_reason": 5})
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await hass.async_block_till_done()
    assert fired == ["emergency"]
    # the code
    assert hass.states.get("event.openmower_events").attributes["message"] == "Emergency stop (code 5)"


async def test_mowing_refused_fires(hass: HomeAssistant, mower: Mower) -> None:
    fired = _fired(hass)
    send(mower, "events/json", refused(reason="BATTERY_LOW", battery_voltage=20.6, limit=21.0, message="Battery low"))
    await hass.async_block_till_done()
    assert fired == ["mowing_refused"]
    state = hass.states.get("event.openmower_events")
    assert state.attributes["reason"] == "BATTERY_LOW"
    assert state.attributes["resume"] == "user"
