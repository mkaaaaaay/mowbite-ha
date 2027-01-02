"""The MQTT side without Home Assistant."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import struct
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext, suppress
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock, patch

import aiomqtt
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mowbite import mower as mower_module
from custom_components.mowbite.mower import (
    CannotConnect,
    InvalidAuth,
    Mower,
    NoMower,
    NotConfirmed,
    NotHeld,
    NotStopped,
    RpcError,
    async_probe,
    normalize_prefix,
)

from .conftest import ACTIONS, ROBOT_STATE, send


@pytest.mark.parametrize(
    ("prefix", "normalized"),
    [(None, ""), ("", ""), ("  ", ""), ("openmower", "openmower/"), ("openmower/", "openmower/"), (" a/b ", "a/b/")],
)
def test_normalize_prefix(prefix: str | None, normalized: str) -> None:
    assert normalize_prefix(prefix) == normalized


def _mower(prefix: str = "") -> Mower:
    mower = Mower("host", 1883, None, None, prefix)
    mower._connected = True
    return mower


def test_state_behind_prefix() -> None:
    mower = _mower("openmower")
    send(mower, "robot_state/json", ROBOT_STATE)
    assert mower.state is None
    send(mower, "openmower/robot_state/json", ROBOT_STATE)
    assert mower.state == ROBOT_STATE
    assert mower.available


def test_bad_payloads_are_ignored() -> None:
    mower = _mower()
    send(mower, "robot_state/json", "not json")
    send(mower, "robot_state/json", [1, 2])
    send(mower, "actions/json", {"no": "list"})
    send(mower, "events/json", "nope")
    assert mower.state is None
    assert mower.actions is None


def test_bad_positions_are_ignored() -> None:
    mower = _mower()
    send(mower, "position/json", '{"x": NaN, "y": 1}')
    send(mower, "position/json", {"x": True, "y": 1})
    assert mower.position is None
    # half a place is no place
    send(mower, "position/json", {"x": 1, "y": None})
    send(mower, "position/json", {"x": 1})
    assert mower.position is None
    send(mower, "position/json", {"x": 1, "y": 2, "heading": "north", "attributes": ["job"]})
    assert mower.position == {"x": 1.0, "y": 2.0, "heading": 0.0, "blades": False, "job_id": ""}
    send(mower, "position/json", {"x": 2, "y": 3, "attributes": {"job_id": 7, "blades": True}})
    assert mower.position["job_id"] == "" and mower.position["blades"] is True


async def test_a_message_it_cant_handle_keeps_the_connection() -> None:
    mower = Mower("host", 1883, None, None, "")
    handled = []
    handle = mower.handle

    def fussy(topic: str, payload: bytes, kept: bool) -> None:
        handled.append(topic)
        if topic == "bad":
            raise ValueError("bad")
        handle(topic, payload, kept)

    mower.handle = fussy  # type: ignore[method-assign]

    async def messages() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(topic="bad", payload=b"", retain=False)
        yield SimpleNamespace(topic="robot_state/json", payload=json.dumps(ROBOT_STATE).encode(), retain=False)
        await asyncio.Event().wait()

    connection = MagicMock()
    connection.__aenter__.return_value = SimpleNamespace(subscribe=AsyncMock(), messages=messages())
    with patch.object(mower_module, "_client", return_value=connection):
        task = asyncio.create_task(mower.run())
        for _ in range(20):
            await asyncio.sleep(0)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    assert handled == ["bad", "robot_state/json"]
    assert mower.state == ROBOT_STATE


def test_actions() -> None:
    mower = _mower()
    assert mower.action_enabled("mower_logic:idle/start_mowing") is None
    send(mower, "actions/json", ACTIONS)
    assert mower.action_enabled("mower_logic:idle/start_mowing") is True
    assert mower.action_enabled("mower_logic:mowing/pause") is False
    # an older OpenMower without that action
    assert mower.action_enabled("mower_logic:idle/reset_job") is False


def test_sensors() -> None:
    mower = _mower()
    calls = []
    mower.add_listener("sensor:om_v_battery", lambda: calls.append(1))
    send(mower, "sensors/om_v_battery/data", "28.410000")
    send(mower, "sensors/om_charge_state/data", "CC")
    send(mower, "sensors/om_mow_motor_temp/data", "25.0")
    assert mower.sensors == {"om_v_battery": 28.41, "om_charge_state": "CC", "om_mow_motor_temp": 25.0}
    assert calls == [1]


def test_a_sensor_that_stops_coming_is_dropped() -> None:
    mower = _mower()
    calls = []
    mower.add_listener("sensor:om_v_charge", lambda: calls.append(1))
    with patch.object(mower_module.time, "monotonic", return_value=1000.0):
        send(mower, "sensors/om_v_charge/data", "28.9")
        send(mower, "sensors/om_v_battery/data", "27.2")
    with patch.object(mower_module.time, "monotonic", return_value=1000.0 + mower_module.STALE_AFTER - 1):
        mower.check()
        assert mower.sensors == {"om_v_charge": 28.9, "om_v_battery": 27.2}
        send(mower, "sensors/om_v_battery/data", "27.1")
    with patch.object(mower_module.time, "monotonic", return_value=1000.0 + mower_module.STALE_AFTER):
        mower.check()
        mower.check()
    # the one that went on coming stays, whoever listens to the other is told once
    assert mower.sensors == {"om_v_battery": 27.1}
    assert calls == [1, 1]
    send(mower, "sensors/om_v_charge/data", "0.2")
    assert mower.sensors["om_v_charge"] == 0.2


def test_events_the_broker_kept() -> None:
    """Handed out on subscribing they're news only from right before the connection, live ones whatever their time."""
    mower = _mower()
    mower._connected_time = 1_800_000_000.0
    seen = []
    mower.add_event_listener(lambda event: seen.append(event["id"]))
    for event_id, t, kept in (
        ("yesterday", 1_800_000_000 - 86400, True),
        ("no time", None, True),
        ("no number", "now", True),
        ("just before", 1_800_000_000 - mower_module.KEPT_EVENT_WITHIN, True),
        # a mower whose clock is behind
        ("live", 1_800_000_000 - 86400, False),
        ("live without", None, False),
    ):
        payload = json.dumps({"id": event_id, "type": "DOCKING_FAILED", "t": t})
        mower.handle("events/json", payload.encode(), kept)
    assert seen == ["just before", "live", "live without"]
    # one of several kept in a list, and its reason isn't taken for the next emergency stop
    kept_list = [
        {"id": "old", "type": "DOCKED", "t": 5},
        {"type": "EMERGENCY", "emergency": True, "reason": "LIFT", "t": 5},
        {"id": "new", "type": "BOOTED", "t": 1_800_000_010},
    ]
    mower.handle("events/json", json.dumps(kept_list).encode(), True)
    assert seen[3:] == ["new"]
    assert mower._emergency_reason is None


def test_events_once_each() -> None:
    mower = _mower()
    seen = []
    mower.add_event_listener(lambda event: seen.append(event["type"]))
    send(mower, "events/json", {"id": "a", "type": "STATE", "state": "MOWING"})
    send(mower, "events/json", {"id": "b", "type": "GPS", "available": False})
    send(mower, "events/json", {"id": "b", "type": "GPS", "available": False})
    send(mower, "events/json", [{"id": "c", "type": "DOCKED"}, {"type": "BOOTED"}])
    send(mower, "events/json", {"id": "d"})
    assert seen == ["STATE", "GPS", "DOCKED", "BOOTED"]


def test_emergency_comes_from_robot_state() -> None:
    mower = _mower()
    seen = []
    mower.add_event_listener(lambda event: seen.append((event["type"], event.get("emergency"), event.get("reason"))))
    # no stop in the first robot_state is nothing to tell
    send(mower, "robot_state/json", ROBOT_STATE)
    assert seen == []
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 0})
    assert seen == [("EMERGENCY", True, None), ("EMERGENCY", False, None)]
    assert mower.emergency_event is None


def test_emergency_on_at_the_first_robot_state() -> None:
    """Home Assistant started while the stop was on: told once, nobody heard of it yet."""
    mower = _mower()
    seen = []
    mower.add_event_listener(lambda event: seen.append((event["type"], event.get("emergency"))))
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    assert seen == [("EMERGENCY", True)]
    assert mower.emergency_event is not None


def test_emergency_with_mower_logics_reason() -> None:
    """mower_logic's own EMERGENCY event isn't a second message, its reason goes with the stop robot_state shows."""
    mower = _mower()
    seen = []
    mower.add_event_listener(lambda event: seen.append((event.get("emergency"), event.get("reason"))))
    send(mower, "robot_state/json", ROBOT_STATE)
    # the reason first, as it mostly comes
    send(mower, "events/json", {"id": "a", "type": "EMERGENCY", "emergency": True, "reason": "4"})
    assert seen == []
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    assert seen == [(True, "4")]
    send(mower, "robot_state/json", ROBOT_STATE)
    # the stop first: told again with the reason, once
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    send(mower, "events/json", {"id": "b", "type": "EMERGENCY", "emergency": True, "reason": "8"})
    send(mower, "events/json", {"id": "c", "type": "EMERGENCY", "emergency": True, "reason": "8"})
    assert seen[2:] == [(True, None), (True, "8")]
    send(mower, "robot_state/json", ROBOT_STATE)
    # a reason from long before isn't this stop's
    now = mower_module.time.monotonic()
    send(mower, "events/json", {"id": "d", "type": "EMERGENCY", "emergency": True, "reason": "2"})
    with patch.object(mower_module.time, "monotonic", return_value=now + mower_module.EMERGENCY_REASON_WITHIN + 1):
        send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    assert seen[-1] == (True, None)


def test_goes_stale_without_robot_state() -> None:
    mower = _mower()
    calls = []
    mower.add_listener("state", lambda: calls.append(1))
    with patch.object(mower_module.time, "monotonic", return_value=1000.0):
        send(mower, "robot_state/json", ROBOT_STATE)
        assert mower.available
    assert len(calls) == 1
    with patch.object(mower_module.time, "monotonic", return_value=1000.0 + mower_module.STALE_AFTER + 1):
        assert not mower.available
        mower.check()
        mower.check()
    assert len(calls) == 2
    with patch.object(mower_module.time, "monotonic", return_value=2000.0):
        send(mower, "robot_state/json", ROBOT_STATE)
        assert mower.available
    assert len(calls) == 3


async def test_going_quiet_reaches_the_entities(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, mower: Mower
) -> None:
    # the 10 s check runs in the event loop, an entity writing its state from a worker thread would raise here
    assert hass.states.get("lawn_mower.openmower").state != "unknown"
    freezer.tick(mower_module.STALE_AFTER + 11)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("lawn_mower.openmower").state == "unknown"
    assert hass.states.get("sensor.openmower_battery").state == "unavailable"


def test_map_keeps_only_numbers_to_draw() -> None:
    """What isn't a number in an outline or a dock's place never reaches the card, it writes them into its svg."""
    mower = _mower()
    bad = '0)"><img src=x onerror=alert(1)>'
    send(
        mower,
        "map/json",
        {
            "areas": [
                {"id": "a", "properties": {"type": "mow"}, "outline": [{"x": 0, "y": 0}, {"x": bad, "y": 1}, {"x": 5, "y": 5}, [1, 2]]},
                {"id": "b", "outline": "nope"},
                "nope",
            ],
            "docking_stations": [
                {"id": "d", "position": {"x": -0.77, "y": 1.28}, "heading": 2.88},
                {"id": "e", "position": {"x": bad, "y": 1}, "heading": 0},
                {"id": "f", "position": {"x": 1, "y": 1}, "heading": bad},
                {"id": "g", "position": {"x": 1, "y": 2}},
                {"id": "h", "position": [1, 2]},
            ],
        },
    )
    assert mower.map is not None
    assert [area["outline"] for area in mower.map["areas"]] == [[{"x": 0.0, "y": 0.0}, {"x": 5.0, "y": 5.0}], []]
    assert mower.map["areas"][0]["properties"] == {"type": "mow"}
    assert [(dock["id"], dock["position"], dock["heading"]) for dock in mower.map["docking_stations"]] == [
        ("d", {"x": -0.77, "y": 1.28}, 2.88),
        ("g", {"x": 1.0, "y": 2.0}, 0.0),
    ]
    assert bad not in json.dumps(mower.map)
    # no docks at all is a map too
    send(mower, "map/json", {"areas": [], "docking_stations": "nope"})
    assert mower.map == {"areas": [], "docking_stations": []}


def test_a_listener_that_fails_doesnt_stop_the_others() -> None:
    mower = _mower()
    calls = []

    def broken() -> None:
        raise ValueError("broken")

    mower.add_listener("state", broken)
    mower.add_listener("state", lambda: calls.append("state"))
    mower.add_change_listener(broken)
    mower.add_change_listener(lambda: calls.append("change"))
    mower.add_event_listener(lambda event: broken())
    mower.add_event_listener(lambda event: calls.append(event["type"]))
    send(mower, "robot_state/json", ROBOT_STATE)
    send(mower, "robot_state/json", ROBOT_STATE)
    send(mower, "events/json", {"id": "a", "type": "DOCKED"})
    assert calls == ["state", "change", "state", "change", "DOCKED", "change"]


async def test_connects_again_after_any_error() -> None:
    """Something unexpected while connected is logged and the mower is connected to again, not left until a reload."""
    mower = Mower("host", 1883, None, None, "")
    connections = []

    async def messages() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(topic="actions/json", payload=json.dumps(ACTIONS).encode(), retain=False)
        yield SimpleNamespace(topic="robot_state/json", payload=json.dumps(ROBOT_STATE).encode(), retain=False)
        if len(connections) == 1:
            raise RuntimeError("unexpected")
        await asyncio.Event().wait()

    def client(*args: object) -> MagicMock:
        connection = MagicMock()
        connection.__aenter__.return_value = SimpleNamespace(subscribe=AsyncMock(), messages=messages())
        connection.__aexit__.return_value = False
        connections.append(connection)
        return connection

    gone = []
    mower.add_listener("state", lambda: gone.append(mower.connected))
    mower.takes_stop = False
    with patch.object(mower_module, "_client", client), patch.object(mower_module, "RECONNECT_MIN", 0):
        task = asyncio.create_task(mower.run())
        for _ in range(40):
            await asyncio.sleep(0)
        assert len(connections) == 2 and mower.connected
        assert mower.actions is not None
        # whether it takes an emergency stop is asked anew
        assert mower.takes_stop is None
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    # the listeners heard it go and come back, and what it took before says nothing once it's gone
    assert False in gone and gone[-1] is False
    assert mower.actions is None


def test_login() -> None:
    mower = _mower()
    needed = []
    mower.add_listener("login", lambda: needed.append(mower.login_needed))
    # a mower without a login says nothing about one, one with its login off lets everyone in
    assert not mower.login_needed
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "open"})
    assert mower.login == "open" and needed == [False]
    # switched on: without a login of its own nothing else comes anymore, with or without a password set there
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "unset"})
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    assert needed == [False, True, True]
    # told again it's no news
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    assert len(needed) == 3
    # with one it's in
    mine = Mower("host", 1883, "ha-abc", "secret", "")
    send(mine, "mowbite/auth/status", {"schema": 1, "state": "set"})
    assert mine.login == "set" and not mine.login_needed


async def test_session_call_once_a_connection() -> None:
    mower = Mower("host", 1883, "ha-abc1234567", "secret", "lab")
    mower._client = SimpleNamespace(publish=AsyncMock())
    # with the login off nothing is sent
    send(mower, "lab/mowbite/auth/status", {"schema": 1, "state": "open"})
    await asyncio.sleep(0)
    mower._client.publish.assert_not_awaited()
    send(mower, "lab/mowbite/auth/status", {"schema": 1, "state": "set"})
    send(mower, "lab/mowbite/auth/status", {"schema": 1, "state": "set"})
    await asyncio.sleep(0)
    mower._client.publish.assert_awaited_once()
    topic, payload = mower._client.publish.await_args.args
    call = json.loads(payload)
    assert topic == "lab/mowbite/auth/session/ha-abc1234567"
    assert (call["jsonrpc"], call["method"], call["params"]) == ("2.0", "auth.devices", {})
    # the answer goes to a client id of its own, as MowBite OS takes one
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,64}", call["client"]) and call["client"] != call["id"]
    # without a login of its own there's no session to call
    anonymous = _mower()
    anonymous._client = SimpleNamespace(publish=AsyncMock())
    send(anonymous, "mowbite/auth/status", {"schema": 1, "state": "set"})
    await asyncio.sleep(0)
    anonymous._client.publish.assert_not_awaited()


async def test_login_turned_down() -> None:
    mower = Mower("host", 1883, "ha-abc", "old", "")
    needed = []
    mower.add_listener("login", lambda: needed.append(mower.login_needed))
    tries = []
    back = asyncio.Event()

    async def messages() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(topic="robot_state/json", payload=json.dumps(ROBOT_STATE).encode(), retain=False)
        yield SimpleNamespace(topic="mowbite/auth/status", payload=b'{"schema": 1, "state": "set"}', retain=True)
        await asyncio.Event().wait()

    let_in_client = SimpleNamespace(subscribe=AsyncMock(), publish=AsyncMock(), messages=messages())

    async def let_in() -> SimpleNamespace:
        await back.wait()
        return let_in_client

    def client(*args: object) -> MagicMock:
        connection = MagicMock()
        connection.__aexit__.return_value = False
        tries.append(connection)
        # the broker's "not authorized", then the mower off, then let in
        connection.__aenter__.side_effect = (aiomqtt.MqttCodeError(5), aiomqtt.MqttError("off"), let_in)[len(tries) - 1]
        return connection

    with patch.object(mower_module, "_client", client), patch.object(mower_module, "RECONNECT_MIN", 0):
        task = asyncio.create_task(mower.run())
        for _ in range(40):
            await asyncio.sleep(0)
        # turned down, and still so while the mower is off
        assert len(tries) == 3 and needed == [True] and mower.login_needed
        back.set()
        for _ in range(40):
            await asyncio.sleep(0)
        assert mower.connected and not mower.login_needed and needed[-1] is False
        # let in, it makes its session call
        assert let_in_client.publish.await_args.args[0] == "mowbite/auth/session/ha-abc"
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class StopBroker:
    """What MowBite OS's broker does with an emergency stop: the answer goes only to the client id that asked."""

    def __init__(self, *answers: dict | None, down: int = 0, wants: str | None = None) -> None:
        self.answers = list(answers)
        self.down = down
        # the username it wants, None for one that takes anyone
        self.wants = wants
        self.logins: list[tuple[object, object]] = []
        self.sent: list[str] = []

    def __call__(self, host, port, username, password, timeout, identifier=None) -> MagicMock:
        self.logins.append((username, password))
        told: asyncio.Queue[SimpleNamespace] = asyncio.Queue()
        topics: list[str] = []

        async def subscribe(topic: str) -> None:
            topics.append(topic)

        async def publish(topic: str, payload: str) -> None:
            assert topic == "lab/mowbite/stop"
            # asked for before the stop goes out, else the answer is missed
            assert topics == [f"lab/mowbite/stop/response/{identifier}"]
            assert re.fullmatch(r"[A-Za-z0-9._-]{1,64}", identifier) and json.loads(payload) == {"client": identifier}
            self.sent.append(identifier)
            answer = self.answers.pop(0) if self.answers else None
            if answer is not None:
                told.put_nowait(SimpleNamespace(topic=topics[0], payload=json.dumps(answer).encode(), retain=False))

        async def messages() -> AsyncIterator[SimpleNamespace]:
            while True:
                yield await told.get()

        connection = MagicMock()
        connection.__aexit__.return_value = False
        if self.down:
            self.down -= 1
            connection.__aenter__.side_effect = aiomqtt.MqttError("off")
        elif self.wants and username != self.wants:
            connection.__aenter__.side_effect = aiomqtt.MqttCodeError(5)
        else:
            connection.__aenter__.return_value = SimpleNamespace(
                subscribe=subscribe, publish=publish, messages=messages()
            )
        return connection


@pytest.fixture
def quick_stop() -> Iterator[None]:
    with (
        patch.object(mower_module, "STOP_RESEND", 0.02),
        patch.object(mower_module, "STOP_CONFIRM", 0.3),
        patch.object(mower_module, "STOP_RETRY", 0.01),
    ):
        yield


@pytest.mark.parametrize("answer", [{"stopped": True, "t": 1.0}, {"stopped": False, "at_rest": True, "t": 1.0}])
async def test_emergency_stop(quick_stop: None, answer: dict) -> None:
    # Home Assistant's own login may be the reason nothing else gets through, the stop goes without it
    mower = Mower("host", 1883, "ha-abc", "old", "lab")
    mower._client = SimpleNamespace(publish=AsyncMock())
    broker = StopBroker(answer)
    with patch.object(mower_module, "_client", broker):
        # at rest it isn't locked, whoever asked has to know
        assert await mower.async_emergency_stop() is answer["stopped"]
    assert broker.logins == [(None, None)] and len(broker.sent) == 1
    # the connection that's there sends one too
    assert mower._client.publish.await_args.args[0] == "lab/mowbite/stop"
    # whoever waits to start it hears of it
    assert mower.stops == 1


async def test_emergency_stop_sent_until_answered(quick_stop: None) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    # lost, then no confirmation, then stopped
    broker = StopBroker(None, {"stopped": False, "t": 1.0}, {"stopped": True, "t": 2.0})
    with patch.object(mower_module, "_client", broker):
        await mower.async_emergency_stop()
    assert len(broker.sent) == 3


async def test_emergency_stop_while_the_broker_starts(quick_stop: None) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    broker = StopBroker({"stopped": True, "t": 1.0}, down=1)
    with patch.object(mower_module, "_client", broker):
        await mower.async_emergency_stop()
    assert len(broker.logins) == 2 and len(broker.sent) == 1


@pytest.mark.parametrize("broker", [StopBroker(), StopBroker(down=99)])
async def test_emergency_stop_not_confirmed(quick_stop: None, broker: StopBroker) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    # what the connection that's there took is no confirmation, and neither is it failing the end of it
    mower._client = SimpleNamespace(publish=AsyncMock(side_effect=aiomqtt.MqttError("gone")))
    with patch.object(mower_module, "_client", broker), pytest.raises(NotConfirmed):
        await mower.async_emergency_stop()


async def test_emergency_stop_at_a_broker_with_its_own_login(quick_stop: None) -> None:
    mower = Mower("host", 1883, "home", "secret", "lab")
    broker = StopBroker({"stopped": True, "t": 1.0}, wants="home")
    with patch.object(mower_module, "_client", broker):
        await mower.async_emergency_stop()
    assert broker.logins == [(None, None), ("home", "secret")]


async def test_emergency_stop_ids_are_its_own(quick_stop: None) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    broker = StopBroker({"stopped": True, "t": 1.0}, {"stopped": True, "t": 2.0})
    with patch.object(mower_module, "_client", broker):
        await asyncio.gather(mower.async_emergency_stop(), mower.async_emergency_stop())
    assert len(set(broker.sent)) == 2


async def test_emergency_stop_isnt_held_up(quick_stop: None) -> None:
    mower = Mower("host", 1883, None, None, "lab")

    async def stuck(*_: object) -> None:
        await asyncio.Event().wait()

    mower._client = SimpleNamespace(publish=stuck)
    with patch.object(mower_module, "_client", StopBroker({"stopped": True, "t": 1.0})):
        async with asyncio.timeout(0.2):
            await mower.async_emergency_stop()


@pytest.mark.parametrize("answer", [None, {"stopped": True, "t": 1.0}])
async def test_emergency_stop_ends_when_closing_fails(quick_stop: None, answer: dict | None) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    broker = StopBroker(answer)

    def client(*args: object, **kwargs: object) -> MagicMock:
        connection = broker(*args, **kwargs)
        # closing it fails as the time runs out, that hides that it did
        connection.__aexit__.side_effect = aiomqtt.MqttError("Operation timed out")
        return connection

    # what the mower confirmed stays confirmed
    ends = nullcontext() if answer else pytest.raises(NotConfirmed)
    with patch.object(mower_module, "_client", client), ends:
        try:
            async with asyncio.timeout(2):
                await mower.async_emergency_stop()
        finally:
            for task in list(mower._emergency_stops):
                task.cancel()
    assert len(broker.logins) == 1


async def test_emergency_stop_outlives_who_asked(quick_stop: None) -> None:
    mower = Mower("host", 1883, None, None, "lab")
    broker = StopBroker(None, {"stopped": True, "t": 1.0})
    with patch.object(mower_module, "_client", broker):
        asked = asyncio.create_task(mower.async_emergency_stop())
        await asyncio.sleep(0)
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asked
        await asyncio.sleep(0.1)
    assert len(broker.sent) == 2 and not mower._emergency_stops


def test_takes_an_emergency_stop() -> None:
    mower = _mower()
    told = []
    mower.add_listener("stop", lambda: told.append(mower.can_emergency_stop))
    mower._connected = True
    # nothing said yet, it may take one
    assert mower.can_emergency_stop
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set", "stop": "true"})
    assert told == [False]
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set", "stop": True})
    assert told == [False, True]
    # a cleared or broken status says nothing about it
    for unreadable in (b"", b"{"):
        mower.handle("mowbite/auth/status", unreadable)
        assert mower.takes_stop is None and mower.can_emergency_stop
    send(mower, "mowbite/auth/status", {"schema": 1, "state": "set"})
    assert not mower.can_emergency_stop
    # never unavailable without a connection: the press would be dropped without an error
    mower._connected = False
    assert mower.can_emergency_stop


async def test_probe_of_a_mower_with_its_login_on() -> None:
    status = SimpleNamespace(topic="mowbite/auth/status", payload=b'{"schema": 1, "state": "set"}', retain=True)

    def client(*told: SimpleNamespace) -> MagicMock:
        async def messages() -> AsyncIterator[SimpleNamespace]:
            for message in told:
                yield message
            await asyncio.Event().wait()

        connection = MagicMock()
        connection.__aenter__.return_value = SimpleNamespace(subscribe=AsyncMock(), messages=messages())
        connection.__aexit__.return_value = False
        return connection

    # without a login the broker takes the connection and says nothing else: told at once, not after the wait
    with patch.object(mower_module, "_client", return_value=client(status)), pytest.raises(InvalidAuth):
        await async_probe("host", 1883, None, None, "")
    # with one the mower is there once robot_state comes
    state = SimpleNamespace(topic="robot_state/json", payload=json.dumps(ROBOT_STATE).encode(), retain=False)
    with patch.object(mower_module, "_client", return_value=client(status, state)):
        await async_probe("host", 1883, "ha-abc", "secret", "")
    with patch.object(mower_module, "_client", return_value=client(status)), pytest.raises(NoMower):
        await async_probe("host", 1883, "ha-abc", "secret", "", timeout=0.05)


PAUSE, HOME = "mower_logic:mowing/pause", "mower_logic:mowing/abort_mowing"
ABORT_UNDOCKING, ABORT_DOCKING = "mower_logic:undocking/abort_undocking", "mower_logic:docking/abort_docking"


class Stopped:
    """A connected mower that goes on to the next of these states with each action it's sent."""

    def __init__(self, *states: dict[str, Any]) -> None:
        self.mower = Mower("host", 1883, None, None, "")
        self.mower._connected = True
        self.sent: list[str] = []
        self._next = list(states)
        self.mower.async_action = self._action
        self.mower.async_rpc = self._rpc
        self.show(self._next.pop(0))

    def show(self, state: dict[str, Any]) -> None:
        send(self.mower, "robot_state/json", {**ROBOT_STATE, **state})

    async def _action(self, action_id: str) -> None:
        self.sent.append(action_id)
        if self._next:
            asyncio.get_running_loop().call_soon(self.show, self._next.pop(0))

    async def _rpc(self, method: str, params: Any = None, timeout: float = 0) -> None:
        await self._action(method)


def _in(current: str, doing: str = "", **more: Any) -> dict[str, Any]:
    return {"current_state": current, "current_sub_state": doing, **more}


@pytest.mark.parametrize(
    ("asked", "states", "sent"),
    [
        (PAUSE, [_in("MOWING"), _in("PAUSED")], [PAUSE]),
        (HOME, [_in("MOWING", "PLANNING"), _in("DOCKING")], [HOME]),
        (HOME, [_in("PAUSED"), _in("DOCKING")], [HOME]),
        (PAUSE, [_in("UNDOCKING"), _in("IDLE")], [ABORT_UNDOCKING]),
        (HOME, [_in("UNDOCKING"), _in("IDLE")], [ABORT_UNDOCKING]),
        # the abort got lost and it started to mow
        (PAUSE, [_in("UNDOCKING"), _in("MOWING"), _in("PAUSED")], [ABORT_UNDOCKING, PAUSE]),
        (HOME, [_in("UNDOCKING"), _in("MOWING"), _in("DOCKING")], [ABORT_UNDOCKING, HOME]),
        # it set off right when it was stopped
        (HOME, [_in("IDLE"), _in("UNDOCKING"), _in("IDLE")], [HOME, ABORT_UNDOCKING]),
        (PAUSE, [_in("DOCKING"), _in("IDLE")], [ABORT_DOCKING]),
        (HOME, [_in("DOCKING"), _in("DOCKING")], [HOME]),
        (PAUSE, [_in("IDLE", "ALIGNING"), _in("IDLE")], [HOME]),
        (HOME, [_in("IDLE", "ALIGNING"), _in("MOWING"), _in("DOCKING")], [HOME, HOME]),
        (PAUSE, [_in("IDLE", "DANCING"), _in("IDLE")], [HOME]),
        (PAUSE, [_in("IDLE", "CALIBRATING"), _in("IDLE")], ["calibration.abort"]),
        (HOME, [_in("IDLE", "SETUP"), _in("IDLE")], ["setup.abort"]),
        (PAUSE, [_in("MANUAL_MOWING", blade_running=1), _in("MANUAL_MOWING", blade_running=0)], [PAUSE]),
    ],
)
async def test_stop_by_state(asked: str, states: list[dict[str, Any]], sent: list[str]) -> None:
    stopped = Stopped(*states)
    await stopped.mower.async_stop(asked)
    assert stopped.sent == sent


@pytest.mark.parametrize("reason", ["OBSTACLE", "NO_POSITION", "POSE_LOST", "POSITION_ACCURACY", "HEADING", "NO_HEADING"])
async def test_a_pause_the_mower_ends_itself_has_to_hold(monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """Waiting for an obstacle or its position the mower is paused already and mows on by itself, that's not done."""
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    held = _in("PAUSED", pause_reason=reason)
    stopped = Stopped(held)
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.05)
    # that one got lost
    stopped.show(held)
    await asyncio.sleep(0.01)
    assert not task.done() and stopped.sent[:2] == [PAUSE, PAUSE]
    stopped.show(_in("PAUSED", pause_reason="MANUAL"))
    await task


async def test_a_pause_that_isnt_confirmed_at_an_obstacle_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.05)
    stopped = Stopped(_in("PAUSED", pause_reason="OBSTACLE"))
    with pytest.raises(mower_module.NotStopped):
        await stopped.mower.async_stop(PAUSE)
    stopped.mower.close()


@pytest.mark.parametrize("more", [{}, {"pause_reason": None}, {"pause_reason": ["OBSTACLE"]}, {"pause_reason": "BLADE_REFUSED"}])
async def test_a_pause_that_waits_for_someone_is_done(more: dict[str, Any]) -> None:
    stopped = Stopped(*[_in("PAUSED", **more)] * 2)
    await stopped.mower.async_stop(PAUSE)
    assert stopped.sent == [PAUSE]


async def test_stop_on_a_docking_retry() -> None:
    """Backing out of the dock to try again it's on its way home already, a pause still stops it there."""
    stopped = Stopped(_in("DOCKING"), _in("UNDOCKING"), _in("IDLE"))
    stopped.show(_in("UNDOCKING"))
    assert stopped.mower.backing_out
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [HOME]
    await stopped.mower.async_stop(PAUSE)
    assert stopped.sent == [HOME, ABORT_UNDOCKING]


async def test_docking_before_a_short_gap_is_a_retry() -> None:
    """Stopped it would stand on the lawn instead of going home."""
    stopped = Stopped(_in("DOCKING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("UNDOCKING"))
    await task
    assert stopped.mower.backing_out and stopped.sent == [HOME]
    stopped.mower.close()


async def test_docking_before_a_gap_is_no_retry() -> None:
    stopped = Stopped(_in("DOCKING"), _in("IDLE"))
    stopped.mower._state_at -= mower_module.STALE_AFTER + 1
    stopped.show(_in("UNDOCKING"))
    assert not stopped.mower.backing_out
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING]


async def test_stop_without_a_fresh_state() -> None:
    """It may do anything meanwhile: what stops it mowing and what stops it leaving, and again once it's known."""
    stopped = Stopped(_in("MOWING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert stopped.sent == [HOME, ABORT_UNDOCKING]
    stopped.show(_in("UNDOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.sent[2:] == [ABORT_UNDOCKING]
    stopped.show(_in("IDLE"))
    await task


async def test_stop_has_to_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenMower in automatic mode goes on from idle at once."""
    monkeypatch.setattr(mower_module, "STOP_HOLDS", 0.05)
    stopped = Stopped(_in("UNDOCKING"), _in("IDLE"))
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert not task.done()
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.06)
    assert stopped.sent == [ABORT_UNDOCKING, HOME]
    # held from now on, not since the idle before
    stopped.show(_in("DOCKING"))
    await asyncio.sleep(0.01)
    assert not task.done()
    await asyncio.sleep(0.05)
    stopped.show(_in("DOCKING"))
    await task


async def test_stop_goes_on_after_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.01)
    stopped = Stopped(_in("UNDOCKING"))
    with pytest.raises(NotStopped):
        await stopped.mower.async_stop(PAUSE)
    # the same state sends nothing again, another one does
    stopped.show(_in("UNDOCKING"))
    await asyncio.sleep(0)
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [ABORT_UNDOCKING, PAUSE]
    stopped.show(_in("PAUSED"))
    await asyncio.sleep(0.01)
    assert stopped.mower._stopping is None


async def test_stop_given_up(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(mower_module, "STOP_WATCH", 0.05)
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Stopped(_in("AREA_RECORDING"))
    with pytest.raises(NotStopped):
        await stopped.mower.async_stop(HOME)
    assert "doesn't show that it stopped" in caplog.text
    assert stopped.sent[:2] == [HOME, HOME]


async def test_a_lost_stop_goes_out_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Stopped(_in("MOWING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    async with asyncio.timeout(5):
        while len(stopped.sent) < 2:
            await asyncio.sleep(0.01)
    assert set(stopped.sent) == {PAUSE}
    stopped.show(_in("PAUSED"))
    await task
    # not once whoever asked heard that it didn't stop
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.03)
    stopped.show(_in("MOWING"))
    stopped.sent.clear()
    with pytest.raises(NotStopped):
        await stopped.mower.async_stop(PAUSE)
    sent = len(stopped.sent)
    await asyncio.sleep(0.05)
    assert len(stopped.sent) == sent
    stopped.mower.close()
    await asyncio.sleep(0)


async def test_a_stop_that_couldnt_be_sent_again() -> None:
    """The first one went out, the mower then starts to mow and the next one fails: it's tried with the next state."""
    stopped = Stopped(_in("UNDOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    send_it = stopped.mower.async_action
    stopped.mower.async_action = AsyncMock(side_effect=aiomqtt.MqttError("timed out"))
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    stopped.mower.async_action = send_it
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [ABORT_UNDOCKING, PAUSE]
    stopped.show(_in("PAUSED"))
    await task


async def test_a_stop_goes_out_again_over_a_new_connection() -> None:
    stopped = Stopped(_in("MOWING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.mower._client = MagicMock()
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [PAUSE, PAUSE]
    stopped.show(_in("PAUSED"))
    await task


async def test_a_second_stop_takes_over() -> None:
    """The first one doesn't count as done, both hear how the second one ends, and only that one is watched."""
    stopped = Stopped(_in("MOWING"))
    first = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    assert not first.done() and stopped.mower._stopping is not None
    stopped.show(_in("UNDOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [HOME, PAUSE, ABORT_UNDOCKING]
    stopped.show(_in("IDLE"))
    await asyncio.gather(first, second)


async def test_a_pause_lets_a_later_way_home_be() -> None:
    stopped = Stopped(_in("MOWING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("PAUSED"))
    await asyncio.sleep(0.01)
    stopped.show(_in("DOCKING"))
    await task
    assert stopped.sent == [PAUSE]


async def test_a_pause_as_it_heads_home_stops_that_too() -> None:
    """It headed home just before the pause got there, where it drops one: never paused, so it's no later way home."""
    stopped = Stopped(_in("MOWING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("DOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [PAUSE, mower_module.ACTION_ABORT_DOCKING]
    stopped.show(_in("IDLE"))
    await task


async def test_idle_right_after_a_start_isnt_stopped() -> None:
    """The mower takes a moment to set off: a pause then goes on until it's seen leaving, and ends that."""
    stopped = Stopped(_in("IDLE"))
    stopped.mower._started_at = time.monotonic()
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE"))
    await asyncio.sleep(0.05)
    assert not task.done()
    stopped.show(_in("UNDOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.sent[-1] == ABORT_UNDOCKING
    stopped.mower._started_at -= mower_module.START_TAKES
    stopped.show(_in("IDLE"))
    await task


async def test_a_start_nobody_confirms_goes_with_its_connection() -> None:
    mower = Mower("host", 1883, None, None, "")
    mower._connected, mower._client = True, AsyncMock()
    here, there = socket.socketpair()
    mower._client._client = MagicMock()
    mower._client._client.socket.return_value = here
    mower._client.publish.side_effect = aiomqtt.MqttError("Operation timed out")
    with here, there:
        with pytest.raises(mower_module.NotStarted):
            await mower.async_action(mower_module.ACTION_START)
        assert mower._client.publish.await_args.kwargs == {"qos": 1, "timeout": mower_module.START_CONFIRM}
        # its end is there to be read, and closing it drops what's unsent
        assert here.recv(1) == b""
        linger = here.getsockopt(socket.SOL_SOCKET, socket.SO_LINGER, 8)
        assert struct.unpack("ii", linger) == (1, 0)


async def test_a_start_nobody_waits_for_goes_too() -> None:
    """An automation that starts over cancels it: it doesn't get there later."""
    mower = Mower("host", 1883, None, None, "")
    mower._connected, mower._client = True, AsyncMock()

    async def publish(*_args: Any, **_how: Any) -> None:
        await asyncio.Event().wait()

    mower._client.publish = publish
    with patch.object(mower_module, "_drop_unsent") as drop:
        task = asyncio.create_task(mower.async_action(mower_module.ACTION_START))
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        drop.assert_called_once_with(mower._client)


async def test_a_second_stop_as_the_first_gave_up() -> None:
    """Nothing went out of either: both hear that there's no connection, and nothing is sent later."""
    mower = Mower("host", 1883, None, None, "")
    with patch.multiple(mower_module, STOP_REACH=0.1, STOP_REPEAT=0.05):
        first = asyncio.create_task(mower.async_stop(PAUSE))
        await asyncio.sleep(0.01)
        # the login was turned down
        mower._reach_until = 0.0
        second = asyncio.create_task(mower.async_stop(PAUSE))
        for stop in (first, second):
            with pytest.raises(CannotConnect):
                await stop
    assert mower._stopping is None and not mower._stop_went


async def test_a_stop_doesnt_wait_for_the_next_attempt() -> None:
    """Off for a while the mower is tried once a minute: whoever stops it has it tried right away."""
    sent: list[str] = []
    tries: list[float] = []

    class Back:
        def __init__(self, *_args: Any, **_more: Any) -> None:
            self._client = MagicMock()

        async def __aenter__(self) -> Self:
            tries.append(time.monotonic())
            if len(tries) < 3:
                raise aiomqtt.MqttError("off")
            return self

        async def __aexit__(self, *_why: object) -> None:
            return None

        async def subscribe(self, _topic: str) -> None:
            return None

        async def publish(self, _topic: str, payload: str) -> None:
            sent.append(payload)

        @property
        def messages(self) -> Any:
            async def none() -> Any:
                await asyncio.Event().wait()
                yield

            return none()

    mower = Mower("host", 1883, None, None, "")
    with (
        patch.object(mower_module, "_client", Back),
        patch.object(mower_module, "RECONNECT_MIN", 60),
        patch.object(mower_module, "RECONNECT_SOON", 0.01),
        patch.object(mower_module, "STOP_REPEAT", 0.01),
        patch.object(mower_module, "STOP_ANSWER", 0.3),
    ):
        task = asyncio.create_task(mower.run())
        await asyncio.sleep(0.05)
        assert len(tries) == 1 and mower.refusal(PAUSE) is None
        with pytest.raises(mower_module.NotStopped):
            await mower.async_stop(PAUSE)
        assert len(tries) == 3 and PAUSE in sent
        mower.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_a_stop_gives_up_reaching_a_mower_that_is_off() -> None:
    mower = Mower("host", 1883, None, None, "")
    with patch.multiple(mower_module, STOP_REACH=0.05, STOP_REPEAT=0.01), pytest.raises(CannotConnect):
        await mower.async_stop(PAUSE)
    assert mower._stopping is None


async def test_a_short_idle_after_docking_is_no_retry() -> None:
    """OpenMower's robot_state misses it, its STATE event doesn't: the mower leaves to mow again."""
    stopped = Stopped(_in("DOCKING"), _in("IDLE"))
    send(stopped.mower, "events/json", {"id": "1", "type": "STATE", "state": "IDLE"})
    send(stopped.mower, "events/json", {"id": "2", "type": "STATE", "state": "UNDOCKING"})
    stopped.show(_in("UNDOCKING"))
    assert not stopped.mower.backing_out
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING]


async def test_backing_out_that_ends_in_mowing() -> None:
    stopped = Stopped(_in("DOCKING"), _in("UNDOCKING"))
    stopped.show(_in("UNDOCKING"))
    await stopped.mower.async_stop(HOME)
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [HOME, HOME]
    stopped.show(_in("DOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.mower._stopping is None


async def test_a_stop_ends_when_it_goes_quiet_leaving_the_dock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Back after a longer gap it may mow because someone wants it to."""
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.05)
    monkeypatch.setattr(mower_module, "STOP_WATCH", 0.05)
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.01)
    monkeypatch.setattr(mower_module, "FRESH_FOR_MOVING", 0.02)
    stopped = Stopped(_in("UNDOCKING"))
    with pytest.raises(NotStopped):
        await stopped.mower.async_stop(HOME)
    async with asyncio.timeout(5):
        while stopped.mower._stopping is not None:
            await asyncio.sleep(0.01)
    sent = len(stopped.sent)
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert len(stopped.sent) == sent


async def test_a_stop_is_watched_as_long_as_it_leaves_the_dock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_WATCH", 0.05)
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.01)
    stopped = Stopped(_in("UNDOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.15)
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent[-1] == HOME
    stopped.show(_in("DOCKING"))
    await task


async def test_a_gap_while_backing_out_doesnt_strand_it() -> None:
    stopped = Stopped(_in("DOCKING"))
    stopped.show(_in("UNDOCKING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert stopped.sent == [HOME]
    stopped.show(_in("DOCKING"))
    await task


async def test_a_second_stop_that_cant_be_sent_keeps_the_first() -> None:
    stopped = Stopped(_in("UNDOCKING"))
    first = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    send_it = stopped.mower.async_action
    stopped.mower.async_action = AsyncMock(side_effect=aiomqtt.MqttError("timed out"))
    second = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert not first.done() and not second.done()
    stopped.mower.async_action = send_it
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [ABORT_UNDOCKING, HOME]
    stopped.show(_in("DOCKING"))
    await asyncio.gather(first, second)


async def test_two_stops_at_once_over_a_broken_connection() -> None:
    """Neither knows whether the other's went out: they go on trying, and one gets there."""
    stopped = Stopped(_in("MOWING"))
    send_it = stopped.mower.async_action
    stopped.mower.async_action = AsyncMock(side_effect=aiomqtt.MqttError("timed out"))
    both = [asyncio.create_task(stopped.mower.async_stop(PAUSE)) for _ in range(2)]
    await asyncio.sleep(0.01)
    assert not any(stop.done() for stop in both)
    stopped.mower.async_action = send_it
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [PAUSE]
    stopped.show(_in("PAUSED"))
    await asyncio.gather(*both)


async def test_a_pause_on_the_way_home_only_ends_that_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_HOLDS", 0.05)
    stopped = Stopped(_in("DOCKING"), _in("IDLE"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    # sent home again right after
    stopped.show(_in("DOCKING"))
    await asyncio.sleep(0.06)
    stopped.show(_in("DOCKING"))
    await task
    assert stopped.sent == [ABORT_DOCKING]


async def test_a_stop_ends_with_the_entry() -> None:
    stopped = Stopped(_in("MOWING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.mower.close()
    with pytest.raises(CannotConnect):
        await task


async def test_stop_outlives_who_asked() -> None:
    stopped = Stopped(_in("UNDOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0)
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent == [ABORT_UNDOCKING, HOME]
    stopped.mower.close()
    await asyncio.sleep(0)


async def test_a_start_ends_the_stop() -> None:
    mower = Mower("host", 1883, None, None, "")
    mower._connected, mower._client = True, AsyncMock()
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    task = asyncio.create_task(mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    await mower.async_action("mower_logic:idle/start_mowing")
    with pytest.raises(NotStopped):
        await task
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "MOWING"})
    await asyncio.sleep(0.01)
    sent = [call.args for call in mower._client.publish.await_args_list]
    assert sent == [("action", ABORT_UNDOCKING), ("action", "mower_logic:idle/start_mowing")]


SET_PAUSE = {"/mower_logic/manual_pause_mowing": True}


class Pausing(Stopped):
    """One with OpenMower 1.5.0 or newer: it takes its own pause, as often as answers says what to answer."""

    def __init__(self, *states: dict[str, Any], answers: list[Any] | None = None) -> None:
        super().__init__(*states)
        self.mower.takes_pause = True
        self.answers = answers

    async def _rpc(self, method: str, params: Any = None, timeout: float = 0) -> Any:
        assert (method, params) == ("params.set", {"params": SET_PAUSE})
        self.sent.append(method)
        answer = SET_PAUSE if self.answers is None else self.answers.pop(0) if self.answers else TimeoutError()
        if isinstance(answer, Exception):
            raise answer
        return answer


async def _until_done(mower: Mower) -> None:
    async with asyncio.timeout(5):
        while mower._stopping is not None:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("asked", [PAUSE, HOME])
@pytest.mark.parametrize("mode", [None, 1, 2])
async def test_a_stopped_undocking_sets_the_pause(asked: str, mode: int | None) -> None:
    """In its automatic mode OpenMower would set off again from idle."""
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"))
    if mode is not None:
        send(stopped.mower, "params/json", {"/mower_logic/automatic_mode": mode})
    task = asyncio.create_task(stopped.mower.async_stop(asked))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE"))
    await task
    assert stopped.sent == [ABORT_UNDOCKING, "params.set"]
    assert stopped.mower._stopping is None and stopped.mower._pausing is None


async def test_no_pause_in_manual_mode_or_when_it_cant() -> None:
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"))
    send(stopped.mower, "params/json", {"/mower_logic/automatic_mode": 0})
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING]
    # older, or MowBite OS
    stopped = Stopped(_in("UNDOCKING"), _in("IDLE"))
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING]


async def test_no_pause_while_it_mows() -> None:
    """OpenMower would go home on it instead of pausing."""
    stopped = Pausing(_in("MOWING"), _in("PAUSED"))
    await stopped.mower.async_stop(PAUSE)
    assert "params.set" not in stopped.sent


async def test_a_pause_on_the_way_home_sets_the_pause() -> None:
    """At once, the mower may set off again before robot_state shows that it stopped."""
    stopped = Pausing(_in("DOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    assert stopped.sent == [ABORT_DOCKING, "params.set"]
    # stopped with the contacts on already
    for _ in range(2):
        stopped.show(_in("IDLE", is_charging=1))
        await asyncio.sleep(0.01)
    await task
    assert stopped.sent == [ABORT_DOCKING, "params.set"]


async def test_going_home_while_docking_sets_no_pause() -> None:
    stopped = Pausing(_in("DOCKING"), _in("DOCKING"))
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [HOME]


async def test_no_pause_for_one_that_had_docked() -> None:
    """Its event says so before robot_state does. The next time it docks counts anew."""
    stopped = Pausing(_in("DOCKING"))
    send(stopped.mower, "events/json", {"id": "1", "type": "DOCKED"})
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=1))
    await task
    assert stopped.sent == [ABORT_DOCKING]
    stopped.show(_in("DOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=0))
    await task
    assert stopped.sent[1:] == [ABORT_DOCKING, "params.set"]


async def test_docked_before_a_gap_counts_no_more() -> None:
    """The connection went before robot_state showed it, by the next one it docks again."""
    stopped = Pausing(_in("DOCKING"))
    send(stopped.mower, "events/json", {"id": "1", "type": "DOCKED"})
    stopped.show(_in("DOCKING"))
    assert stopped.mower._docked
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    stopped.show(_in("DOCKING"))
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=0))
    await task
    assert stopped.sent == [ABORT_DOCKING, "params.set"]


async def test_leaving_long_ago_isnt_seen() -> None:
    stopped = Pausing(_in("UNDOCKING"))
    stopped.mower._state_at -= mower_module.HOMEWARD_FOR + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=1))
    await task
    assert stopped.sent == [HOME, ABORT_UNDOCKING]


async def test_a_pause_due_outlives_a_gap_after_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopped as it left and seen idle, the stop that goes out in the gap doesn't make it one nobody saw."""
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    monkeypatch.setattr(mower_module, "STOP_HOLDS", 0.03)
    stopped = Pausing(_in("UNDOCKING"), answers=[TimeoutError()] * 2 + [SET_PAUSE] * 9)
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=1))
    await asyncio.sleep(0.005)
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    async with asyncio.timeout(5):
        while HOME not in stopped.sent:
            await asyncio.sleep(0.005)
    assert stopped.mower._pause_due and not stopped.mower._pause_unsure
    async with asyncio.timeout(5):
        while not task.done():
            stopped.show(_in("IDLE", is_charging=1))
            await asyncio.sleep(0.01)
    await task
    assert stopped.sent.count("params.set") == 3


async def test_a_lost_pause_is_let_be_once_it_docked() -> None:
    stopped = Pausing(_in("DOCKING"), answers=[])
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    send(stopped.mower, "events/json", {"id": "1", "type": "DOCKED"})
    send(stopped.mower, "events/json", {"id": "2", "type": "STATE", "state": "IDLE"})
    stopped.show(_in("IDLE", is_charging=1))
    await task
    assert stopped.sent == [ABORT_DOCKING, "params.set"] and not stopped.mower._pause_due


def test_docked_until_it_leaves() -> None:
    mower = _mower()
    for leaves in ("event", "state"):
        send(mower, "events/json", {"type": "DOCKED"})
        send(mower, "robot_state/json", ROBOT_STATE)
        assert mower._docked
        if leaves == "event":
            send(mower, "events/json", {"type": "STATE", "state": "UNDOCKING"})
        else:
            send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
        assert not mower._docked


async def test_the_pause_waits_for_a_fresh_state() -> None:
    """Unheard it may mow and would go home: only once it shows that it stands."""
    stopped = Pausing(_in("MOWING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    assert stopped.sent == [PAUSE, ABORT_UNDOCKING]
    stopped.show(_in("IDLE", is_charging=0))
    await asyncio.sleep(0.01)
    assert stopped.sent == [PAUSE, ABORT_UNDOCKING, "params.set"]
    stopped.show(_in("IDLE", is_charging=0))
    await task


@pytest.mark.parametrize("lost", [TimeoutError(), CannotConnect(), RpcError("no"), aiomqtt.MqttError("gone"), {}, {"/mower_logic/manual_pause_mowing": False}])
async def test_a_pause_that_got_lost_is_set_again(monkeypatch: pytest.MonkeyPatch, lost: Any) -> None:
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"), answers=[lost, SET_PAUSE])
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert not task.done()
    await asyncio.sleep(0.03)
    stopped.show(_in("IDLE"))
    await task
    assert stopped.sent == [ABORT_UNDOCKING, "params.set", "params.set"]


async def test_a_pause_that_cant_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever asked hears it, and the stop goes out again when it sets off."""
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.03)
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"), answers=[])
    with pytest.raises(NotHeld):
        await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING, "params.set"]
    stopped.show(_in("MOWING"))
    await asyncio.sleep(0.01)
    assert stopped.sent[2:] == [HOME]
    stopped.show(_in("DOCKING"))
    await _until_done(stopped.mower)
    assert stopped.mower._pausing is None


async def test_a_pause_is_given_up(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(mower_module, "STOP_WATCH", 0.03)
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"), answers=[])
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.03)
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.05)
    stopped.show(_in("IDLE"))
    with pytest.raises(NotHeld):
        await task
    await _until_done(stopped.mower)
    assert "doesn't take its pause" in caplog.text and stopped.mower._pausing is None


async def test_a_second_stop_still_sets_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE"), answers=[TimeoutError(), SET_PAUSE])
    first = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.04)
    stopped.show(_in("IDLE"))
    await asyncio.gather(first, second)
    assert stopped.sent.count("params.set") == 2


async def test_a_start_ends_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set after the start it would send the mower home again."""
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    mower = Mower("host", 1883, None, None, "")
    mower._connected, mower._client, mower.takes_pause = True, AsyncMock(), True
    mower.async_rpc = AsyncMock(side_effect=TimeoutError)
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    task = asyncio.create_task(mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    send(mower, "robot_state/json", ROBOT_STATE)
    await mower.async_action("mower_logic:idle/start_mowing")
    with pytest.raises(NotStopped):
        await task
    asked = mower.async_rpc.await_count
    await asyncio.sleep(0.05)
    assert mower.async_rpc.await_count == asked > 0


@pytest.mark.parametrize("shown", ["MOWING", "PAUSED", None])
async def test_a_lost_pause_isnt_set_again_once_it_may_mow(monkeypatch: pytest.MonkeyPatch, shown: str | None) -> None:
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Pausing(_in("UNDOCKING"), answers=[])
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    if shown is None:
        stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    else:
        monkeypatch.setattr(mower_module, "STOP_HOLDS", 0.08)
        stopped.show(_in(shown))
    await asyncio.sleep(0.07)
    assert stopped.sent.count("params.set") == 1
    monkeypatch.setattr(mower_module, "STOP_HOLDS", 0)
    stopped.show(_in("PAUSED"))
    await task


async def test_no_word_of_having_stopped_from_an_old_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_ANSWER", 0.03)
    stopped = Pausing(_in("IDLE"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    with pytest.raises(NotStopped) as err:
        await stopped.mower.async_stop(HOME)
    assert err.type is NotStopped
    stopped.mower.close()


async def test_no_pause_for_one_that_stood_in_its_dock() -> None:
    """Sent home after a gap it just goes on charging, its automatic mode stays as it is."""
    stopped = Pausing(_in("IDLE", is_charging=1))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE", is_charging=1))
    await task
    assert stopped.sent == [HOME, ABORT_UNDOCKING]
    # one seen leaving gets it, also with the contacts still on
    stopped = Pausing(_in("UNDOCKING"), _in("IDLE", is_charging=1), answers=[TimeoutError(), SET_PAUSE])
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert stopped.mower._pause_due and not task.done()
    stopped.mower.close()
    with pytest.raises(CannotConnect):
        await task


@pytest.mark.parametrize("before", [True, False])
async def test_the_pause_of_one_seen_leaving_outlives_a_gap(monkeypatch: pytest.MonkeyPatch, before: bool) -> None:
    """Also with the contacts still on: the stop went out before the gap, or in it."""
    monkeypatch.setattr(mower_module, "STOP_REPEAT", 0.02)
    stopped = Pausing(_in("UNDOCKING", is_charging=1), answers=[TimeoutError(), SET_PAUSE] if before else None)
    if not before:
        stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    if before:
        stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
        await asyncio.sleep(0.04)
        assert stopped.sent[-2:] == [HOME, ABORT_UNDOCKING]
    for _ in range(3):
        stopped.show(_in("IDLE", is_charging=1))
        await asyncio.sleep(0.01)
    await task
    assert stopped.sent[-1] == "params.set"


async def test_the_pause_after_an_abort_that_may_have_gone_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mower_module, "STOP_HOLDS", 0.03)
    stopped = Pausing(_in("IDLE"))
    stopped.mower.async_action = AsyncMock(side_effect=[None, aiomqtt.MqttError("timed out")])
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("UNDOCKING"))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE"))
    await asyncio.sleep(0.04)
    stopped.show(_in("IDLE"))
    await asyncio.sleep(0.01)
    stopped.show(_in("IDLE"))
    await task
    assert stopped.sent == ["params.set"]


async def test_out_of_the_dock_after_a_long_gap_is_no_retry() -> None:
    stopped = Stopped(_in("DOCKING"))
    stopped.show(_in("UNDOCKING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    stopped.show(_in("UNDOCKING"))
    assert stopped.mower.backing_out
    # waiting for its GPS fix in between still is one, aborted it would stand on the lawn
    stopped.mower._state_at -= mower_module.STALE_AFTER + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    stopped.show(_in("UNDOCKING"))
    await task
    assert stopped.sent == [HOME] and stopped.mower.backing_out
    stopped.mower.close()
    stopped.sent.clear()
    stopped.mower._state_at -= mower_module.HOMEWARD_FOR + 1
    stopped.show(_in("UNDOCKING"))
    assert not stopped.mower.backing_out
    stopped._next.append(_in("IDLE"))
    await stopped.mower.async_stop(HOME)
    assert stopped.sent == [ABORT_UNDOCKING]


async def test_go_home_after_a_long_gap_stops_leaving_too() -> None:
    stopped = Stopped(_in("DOCKING"))
    stopped.mower._state_at -= mower_module.HOMEWARD_FOR + 1
    task = asyncio.create_task(stopped.mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    assert stopped.sent == [HOME, ABORT_UNDOCKING]
    stopped.show(_in("DOCKING"))
    await task


async def test_a_pause_after_a_gap_ends_the_way_home() -> None:
    stopped = Stopped(_in("MOWING"))
    stopped.mower._state_at -= mower_module.FRESH_FOR_MOVING + 1
    task = asyncio.create_task(stopped.mower.async_stop(PAUSE))
    await asyncio.sleep(0.01)
    stopped.show(_in("DOCKING"))
    await asyncio.sleep(0.01)
    assert stopped.sent[-1] == ABORT_DOCKING and not task.done()
    stopped.show(_in("IDLE"))
    await task


async def test_a_start_on_its_way_lets_a_later_stop_be() -> None:
    mower = Mower("host", 1883, None, None, "")
    mower._connected, mower._client = True, AsyncMock()
    gate = asyncio.Event()
    sent: list[str] = []

    async def publish(_topic: str, payload: str, **_how: Any) -> None:
        sent.append(payload)
        if payload == mower_module.ACTION_START:
            await gate.wait()

    mower._client.publish = publish
    send(mower, "robot_state/json", ROBOT_STATE)
    start = asyncio.create_task(mower.async_action(mower_module.ACTION_START))
    await asyncio.sleep(0.01)
    stop = asyncio.create_task(mower.async_stop(HOME))
    await asyncio.sleep(0.01)
    gate.set()
    await start
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    await asyncio.sleep(0.01)
    assert sent == [mower_module.ACTION_START, HOME, ABORT_UNDOCKING]
    send(mower, "robot_state/json", ROBOT_STATE)
    mower._started_at -= mower_module.START_TAKES
    send(mower, "robot_state/json", ROBOT_STATE)
    await stop


def test_the_pause_while_leaving_is_no_way_home() -> None:
    """OpenMower says so twice a second until it stopped, the mower stays where it is."""
    mower = _mower()
    told: list[dict[str, Any]] = []
    mower.add_event_listener(told.append)
    paused = {"type": "DOCKING", "reason": "Manual pause"}
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "UNDOCKING"})
    send(mower, "events/json", {"id": "1", "type": "STATE", "state": "UNDOCKING"})
    send(mower, "events/json", {"id": "2", **paused})
    send(mower, "events/json", {"id": "3", "type": "DOCKING", "reason": "Rain detected"})
    assert [event["id"] for event in told] == ["1", "3"]
    # mowing by now, robot_state comes a moment later
    send(mower, "events/json", {"id": "4", "type": "STATE", "state": "MOWING"})
    send(mower, "events/json", {"id": "5", **paused})
    assert told[-1]["id"] == "5"
    # on its way home it's no news any more
    send(mower, "events/json", {"id": "6", "type": "STATE", "state": "DOCKING"})
    send(mower, "robot_state/json", {**ROBOT_STATE, "current_state": "DOCKING"})
    send(mower, "events/json", {"id": "7", **paused})
    assert told[-1]["id"] == "6"


async def test_stop_without_connection() -> None:
    mower = Mower("host", 1883, None, None, "")
    with pytest.raises(CannotConnect):
        await mower.async_stop(PAUSE)
    mower._connected, mower._client = True, AsyncMock()
    mower._client.publish.side_effect = aiomqtt.MqttError("gone")
    with pytest.raises(CannotConnect):
        await mower.async_stop(PAUSE)


def test_refusal() -> None:
    mower = Mower("host", 1883, None, None, "")
    start, home = "mower_logic:idle/start_mowing", "mower_logic:mowing/abort_mowing"
    assert mower.refusal(start) == "not_connected"
    mower._connected = True
    # nothing known yet: nothing that sets it moving, the rest is the mower's to take or drop
    assert mower.refusal(start) == "action_unavailable"
    assert mower.refusal(home) is None
    send(mower, "robot_state/json", ROBOT_STATE)
    assert mower.refusal(start) == "action_unavailable"
    send(mower, "actions/json", ACTIONS)
    assert mower.refusal(start) is None
    # stopping goes out whatever the list says: an empty or old one mustn't keep a driving mower from pausing
    assert mower.refusal(home) is None
    send(mower, "actions/json", [])
    assert mower.refusal("mower_logic:mowing/pause") is None
    assert mower.refusal(home) is None
    assert mower.refusal(start) == "action_unavailable"
    send(mower, "actions/json", ACTIONS)
    # the mower goes on offering start while its emergency stop is on
    send(mower, "robot_state/json", {**ROBOT_STATE, "emergency": 1})
    assert mower.refusal(start) == "emergency_active"
    assert mower.refusal("mower_logic/reset_emergency") is None
    send(mower, "robot_state/json", ROBOT_STATE)
    now = mower_module.time.monotonic()
    # setting it moving or releasing it takes a robot_state of the last seconds, the mower still counts as there
    with patch.object(mower_module.time, "monotonic", return_value=now + mower_module.FRESH_FOR_MOVING + 1):
        assert mower.available
        assert mower.refusal(start) == "action_unavailable"
        assert mower.refusal("mower_logic/reset_emergency") == "action_unavailable"
        assert mower.refusal(home) is None
    with patch.object(mower_module.time, "monotonic", return_value=now + mower_module.STALE_AFTER + 1):
        assert mower.refusal(start) == "action_unavailable"
    # while it isn't known whether MowBite OS's interface fits, nothing sets it moving or releases it
    mower.misfit = None
    assert mower.refusal(start) == "action_unavailable"
    assert mower.refusal("mower_logic/reset_emergency") == "action_unavailable"
    assert mower.refusal(home) is None


def test_only_finite_numbers() -> None:
    mower = _mower()
    send(mower, "sensors/om_v_battery/data", "26.4")
    for bad in ("nan", "inf", "-inf"):
        send(mower, "sensors/om_v_battery/data", bad)
    assert mower.sensors == {"om_v_battery": 26.4}
    # a datum that isn't a number is no datum, the tracker would work out a place with it
    send(mower, "params/json", '{"/ll/services/gps/datum_lat": NaN, "/ll/services/gps/datum_long": 10.5}')
    assert mower.datum is None
    send(mower, "params/json", {"/ll/services/gps/datum_lat": 52.2, "/ll/services/gps/datum_long": 10.5})
    assert mower.datum == {"lat": 52.2, "lon": 10.5}
    history = {
        "segments": [
            {"attributes": {"blades": True}, "points": [[0, 0], ["1", 0], [1, None], [2, 0, 9]]},
            {"attributes": "nope", "points": [[3, 0]]},
            "nope",
        ],
        "buffer": [[4, 0], [float("nan"), 0], "nope"],
    }
    assert mower_module._history(history) == [(0.0, 0.0, True), (2.0, 0.0, True), (3.0, 0.0, False), (4.0, 0.0, False)]
    assert mower_module._history({"segments": "nope", "buffer": 5}) == []


def test_the_position_counts_while_it_comes() -> None:
    mower = _mower()
    send(mower, "robot_state/json", ROBOT_STATE)
    assert mower.live_position is None
    assert mower.pose["x"] == ROBOT_STATE["pose"]["x"]
    now = mower_module.time.monotonic()
    send(mower, "position/json", {"x": 1, "y": 2, "heading": 0.5})
    assert mower.live_position == {"x": 1.0, "y": 2.0, "heading": 0.5, "blades": False, "job_id": ""}
    # it stopped coming: robot_state's pose is the newer one then
    with patch.object(mower_module.time, "monotonic", return_value=now + mower_module.STALE_AFTER + 1):
        assert mower.live_position is None
    # a pose that's no object is none
    send(mower, "robot_state/json", {**ROBOT_STATE, "pose": [1, 2]})
    assert mower.pose == {}


def test_the_area_goes_with_its_job() -> None:
    mower = _mower()
    send(mower, "events/json", {"id": "1", "type": "AREA", "area_id": "front", "area_name": "Front", "job_id": "j1"})
    send(mower, "position/json", {"x": 1, "y": 1, "attributes": {"job_id": "j1"}})
    assert (mower.area, mower.area_id) == ("Front", "front")
    # the next job's AREA event got lost: it isn't on the last job's area
    send(mower, "position/json", {"x": 1, "y": 1, "attributes": {"job_id": "j2"}})
    assert (mower.area, mower.area_id) == (None, None)
    send(mower, "events/json", {"id": "2", "type": "AREA", "area_id": "back", "area_name": "Back", "job_id": "j2"})
    assert mower.area_id == "back"
    # and not after it stopped mowing
    send(mower, "events/json", {"id": "3", "type": "STATE", "state": "DOCKING"})
    assert (mower.area, mower.area_id) == (None, None)


async def test_rpc_error_says_what_the_mower_said() -> None:
    mower = _mower()
    mower._client = SimpleNamespace(publish=AsyncMock())
    task = asyncio.create_task(mower.async_rpc("planner.plan", {"area_id": "front"}))
    await asyncio.sleep(0)
    request = json.loads(mower._client.publish.await_args.args[1])
    error = {"code": -32000, "message": "the body doesn't fit", "data": {"code": "BODY_OUT"}}
    send(mower, "rpc/response", {"id": request["id"], "error": error})
    with pytest.raises(mower_module.RpcError) as err:
        await task
    assert (err.value.code, err.value.data, str(err.value)) == (-32000, {"code": "BODY_OUT"}, "the body doesn't fit")


async def test_rpc_params_always_an_object() -> None:
    """Older MowBite OS hosts turn down params that aren't an object: none given or a list goes out as {}."""
    mower = _mower()
    mower._client = SimpleNamespace(publish=AsyncMock())
    for given, sent in ((None, {}), ([], {}), ({"date": "20261212"}, {"date": "20261212"})):
        task = asyncio.create_task(mower.async_rpc("events.history", given))
        await asyncio.sleep(0)
        request = json.loads(mower._client.publish.await_args.args[1])
        assert request["params"] == sent
        send(mower, "rpc/response", {"id": request["id"], "result": []})
        await task


async def test_action_needs_a_connection() -> None:
    mower = _mower()
    with pytest.raises(mower_module.CannotConnect):
        await mower.async_action("mower_logic:idle/start_mowing")
