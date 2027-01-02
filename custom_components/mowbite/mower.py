"""The connection to one OpenMower over its MQTT broker."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import socket
import struct
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from typing import Any, ClassVar

import aiomqtt

from . import door as doors
from .door import Door, NotTheMower, WrongKey

_LOGGER = logging.getLogger(__name__)

# what xbot_monitoring publishes, behind the prefix the mower was set up with
TOPIC_STATE = "robot_state/json"
TOPIC_ACTIONS = "actions/json"
TOPIC_SENSOR_INFOS = "sensor_infos/json"
TOPIC_SENSORS = "sensors/+/data"
TOPIC_EVENTS = "events/json"
TOPIC_POSITION = "position/json"
TOPIC_MAP = "map/json"
# OpenMower's parameters, kept by the broker
TOPIC_PARAMS = "params/json"
TOPIC_ACTION = "action"
TOPIC_RPC_REQUEST = "rpc/request"
# answers and errors both come here, told apart by "error"
TOPIC_RPC_RESPONSE = "rpc/response"
# whether MowBite OS's broker wants a login, readable without one; a mower without a login has no such topic
TOPIC_LOGIN = "mowbite/auth/status"
# the login's states in which the broker lets only those in who logged in: on without a password yet, on with one
LOGIN_ON = ("unset", "set")
# calls under a login of its own, on the topic of its username
TOPIC_SESSION = "mowbite/auth/session/"
# what anyone may ask it, answered on the client id of who asked
TOPIC_REQUEST = "mowbite/auth/request"
TOPIC_RESPONSE = "mowbite/auth/response/"
# the session topic behind the encrypted door
TOPIC_DOOR_SESSION = "mowbite/tls/auth/session/"
# stops MowBite OS like STOP at the mower, taken from anyone with or without a login. it answers on /response/<client>
TOPIC_STOP = "mowbite/stop"

ACTION_START = "mower_logic:idle/start_mowing"
ACTION_PAUSE = "mower_logic:mowing/pause"
ACTION_CONTINUE = "mower_logic:mowing/continue"
ACTION_HOME = "mower_logic:mowing/abort_mowing"
# both stop the mower where it is
ACTION_ABORT_UNDOCKING = "mower_logic:undocking/abort_undocking"
ACTION_ABORT_DOCKING = "mower_logic:docking/abort_docking"
ACTION_SKIP_AREA = "mower_logic:mowing/skip_area"
ACTION_RESET_EMERGENCY = "mower_logic/reset_emergency"
# drops an interrupted job, only there while idle with one (needs an OpenMower that has it)
ACTION_RESET_JOB = "mower_logic:idle/reset_job"
# skips the rest of the path or outline loop it's on (needs an OpenMower that has it)
ACTION_SKIP_PATH = "mower_logic:mowing/skip_path"

# what sets the mower moving: held back while its emergency stop is on, or while its state or what it takes right
# now isn't known
MOVING = frozenset({ACTION_START, ACTION_CONTINUE})
# what isn't sent to a MowBite OS whose interface this integration doesn't speak, or before it said which one: what
# sets it moving and what releases it. it also needs a fresh robot_state
HELD_ON_MISFIT = MOVING | {ACTION_RESET_EMERGENCY}
# stopping goes out whenever there's a connection, also when the action list doesn't offer it (empty after a restart
# of the mower's monitoring, or old): one the mower doesn't take is dropped there. sent with async_stop, the mower
# takes these two only while it mows
STOPPING = frozenset({ACTION_PAUSE, ACTION_HOME})

# what MowBite OS drives for while its state is IDLE (robot_state's current_sub_state, there in capitals): to a place,
# a calibration drive, a step of its setup, straight ahead to find its heading
IDLE_DRIVES = ("driving", "calibrating", "setup", "aligning")
# the calls that end those of them no action ends
STOP_CALLS = {"CALIBRATING": "calibration.abort", "SETUP": "setup.abort"}
STOP_CALL_TIMEOUT = 5
# OpenMower's own pause: with it the mower doesn't set off by itself, the next start takes it off (1.5.0 and newer take
# it over params.set). and its automatic mode, 0 when it never sets off by itself
PARAM_PAUSE = "/mower_logic/manual_pause_mowing"
PARAM_AUTOMATIC = "/mower_logic/automatic_mode"
RPC_SET_PARAMS = "params.set"
# why it heads home with that pause set (its DOCKING event)
PAUSE_REASON = "Manual pause"
PAUSE_STATES = ("UNDOCKING", "DOCKING", "IDLE")
# pause_reason of the pauses MowBite OS ends by itself (resume auto of its STATE event): an obstacle, the position
PAUSE_ENDS = {"OBSTACLE", "NO_POSITION", "POSE_LOST", "POSITION_ACCURACY", "HEADING", "NO_HEADING"}
# a stop counts once the mower stood or headed home this long (s): it may be about to set off, or go on by itself
STOP_HOLDS = 2
# whoever stops it hears after this long (s) that it hasn't stopped
STOP_ANSWER = 15
# the same stop again after this long (s) while the mower goes on doing the same, for STOP_ANSWER: one can get lost
STOP_REPEAT = 4
# this long (s) a stop is sent again whenever the mower does something else: OpenMower loses one that comes while it
# waits after the GPS fix (gps_wait_time, up to 60 s) and starts to mow
STOP_WATCH = 90
# an emergency stop is sent again after this long (s) without an answer, and given up on after STOP_CONFIRM
STOP_RESEND = 2
STOP_CONFIRM = 8
# how long the broker may take for each step of it (s), paho gives its tcp connect 5
STOP_CONNECT = 3
STOP_RETRY = 0.5
# unheard for longer than this (s) one that was on its way home may be up to something else, a docking retry takes a
# few minutes at most
HOMEWARD_FOR = 300

# keys listeners can ask for, sensors are "sensor:<id>"
KEY_STATE = "state"
KEY_ACTIONS = "actions"
# position/json, several times a second while driving
KEY_POSITION = "position"
# whether Home Assistant needs a login of its own at the mower
KEY_LOGIN = "login"
# whether the mower takes an emergency stop
KEY_STOP = "stop"
# whether it has an encrypted door that can't be used
KEY_DOOR = "door"
# the key it logs in with or where its door is changed, to be kept
KEY_ACCESS = "access"
# why the encrypted door it was reached by is no way in anymore: another key behind it, or the mower has none now
DOOR_KEY = "key"
DOOR_GONE = "gone"

# robot_state comes about once a second while ros runs, this long without it the mower counts as gone
# even if the broker is still there. the sensors come as often, each one counts as long after it came last
STALE_AFTER = 30
# what sets it moving or releases it goes out only with a robot_state at most this old (s), like the app does it
FRESH_FOR_MOVING = 5
RECONNECT_MIN = 5
RECONNECT_MAX = 60
# back right away after moving to the encrypted door or renewing the key (s)
RECONNECT_SOON = 1
# a stop without a connection has the mower tried right away, again and again for this long (s): an attempt that hangs
# (10 s) and the one after it
STOP_REACH = 11
# a start or emergency reset the broker didn't confirm after this long (s) is taken back with its connection
START_CONFIRM = 5
# idle doesn't count as stopped this long (s) after a start went out, the mower may not have got to it yet
START_TAKES = 5

# a connection dropped on purpose counts as there this long (s), what's to stop the mower waits for it
BACK_WITHIN = 10
# the encrypted door is asked for a sign of life this often (s), and has as long for each step of connecting
DOOR_KEEPALIVE = 30
# the mower is there and has a door, but it's shut: told after this long (s)
DOOR_SHUT_AFTER = 300

# how long the mower's login may take to answer (s)
HOST_ANSWER = 8
# what didn't work out with the encrypted door is tried again after this long (s)
DOOR_AGAIN = 600
# the mower has no door anymore once it says so for this long (s), not while it's just starting
DOOR_GONE_AFTER = 600
# the broker drops the connection once it has the new key, after this long (s) it's left by itself
REKEY_DROP = 5
# with a new key the mower may have or not, both are tried this often before a login is asked for
REFUSALS = 6

# connack codes for a wrong login, mqtt 3.1.1 and 5
_AUTH_CODES = {4, 5, 134, 135}

RPC_TIMEOUT = 20

# mower_logic says why it stopped on events/json, a moment before or after robot_state shows the stop (s)
EMERGENCY_REASON_WITHIN = 5

# an event the broker kept is news only when it's from this long before connecting at most (s)
KEPT_EVENT_WITHIN = 60


class CannotConnect(Exception):
    """The broker can't be reached."""

    key = "not_connected"


class NotStarted(CannotConnect):
    """The broker didn't confirm a start or the emergency reset, the connection went with it. It may have got there all
    the same."""

    key = "not_started"


class InvalidAuth(Exception):
    """The broker turned the login down."""


class NotStopped(Exception):
    """The mower got the stop but doesn't show that it stopped."""

    key = "not_stopped"


class NotHeld(NotStopped):
    """It stopped, but OpenMower's own pause couldn't be set: it may set off again by itself."""

    key = "not_held"


class NotConfirmed(Exception):
    """The mower didn't confirm the emergency stop, it isn't known whether it got there."""


class NoMower(Exception):
    """The broker is there but no mower publishes behind that prefix."""


class RpcError(Exception):
    """The mower answered an rpc with an error, or doesn't know the method. code: the json-rpc error code, data: what
    the error says beyond its text (the planner's own code for why, say)."""

    def __init__(self, message: str, code: int | None = None, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


class Track:
    """Where the mower drove in the current job, with whether the blades were on.

    the same as the MowBite app keeps it: emptied when a new job starts, kept after the job until the next one
    """

    MAX_POINTS = 30000
    # closer than this to the last point is no new point, unless the blades went on or off
    STEP = 0.05

    def __init__(self) -> None:
        self.job_id: str | None = None
        self.points: list[tuple[float, float, bool]] = []
        # goes up whenever points are dropped or replaced, then the card needs all of them again
        self.generation = 0

    def add(self, x: float, y: float, blades: bool, job_id: str) -> bool:
        """A pose from position/json, True when it's a new point."""
        if not job_id:
            return False
        if job_id != self.job_id:
            self.job_id = job_id
            self.points = []
            self.generation += 1
        if self.points:
            lx, ly, lb = self.points[-1]
            if lb == blades and math.hypot(x - lx, y - ly) < self.STEP:
                return False
        self.points.append((round(x, 2), round(y, 2), blades))
        if len(self.points) > self.MAX_POINTS:
            self.points = self.points[-self.MAX_POINTS // 2 :]
            self.generation += 1
        return True

    def seed(self, job_id: str, recorded: list[tuple[float, float, bool]]) -> None:
        """What the mower recorded of the job before Home Assistant was there, in front of what came since."""
        if job_id != self.job_id or not recorded:
            return
        self.points = [(round(x, 2), round(y, 2), b) for x, y, b in recorded][-self.MAX_POINTS :] + self.points
        self.points = self.points[-self.MAX_POINTS :]
        self.generation += 1


def _history(result: Any) -> list[tuple[float, float, bool]]:
    """position.history's answer as points: the recorded segments, then what's still in its buffer."""
    points: list[tuple[float, float, bool]] = []
    if not isinstance(result, dict):
        return points
    blades = False

    def take(found: Any) -> None:
        for point in found if isinstance(found, list) else []:
            if (xy := finite_numbers(point, 2)) is not None:
                points.append((xy[0], xy[1], blades))

    segments = result.get("segments")
    for segment in segments if isinstance(segments, list) else []:
        if not isinstance(segment, dict):
            continue
        attributes = segment.get("attributes")
        blades = bool(attributes.get("blades")) if isinstance(attributes, dict) else False
        take(segment.get("points"))
    take(result.get("buffer"))
    return points


def normalize_prefix(prefix: str | None) -> str:
    """The prefix as it goes in front of a topic: empty, or ending with a slash."""
    prefix = (prefix or "").strip()
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return prefix


def _json(payload: bytes | bytearray | str) -> Any:
    try:
        return json.loads(payload)
    except ValueError:
        return None


def finite_number(value: Any) -> float | None:
    """A finite number, not a bool."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _emergency_code(reason: Any) -> bool:
    """Whether it's an emergency stop's reason: mower_logic's as text, or the bits of the reasons as a number."""
    if isinstance(reason, str):
        return bool(reason)
    return isinstance(reason, int) and not isinstance(reason, bool) and reason > 0


def finite_numbers(values: Any, count: int) -> list[float] | None:
    """The first count entries of a list as finite numbers, None when it's shorter or one of them isn't one."""
    if not isinstance(values, list) or len(values) < count:
        return None
    numbers = [finite_number(value) for value in values[:count]]
    return None if None in numbers else numbers


def _point(point: Any) -> dict[str, float] | None:
    if not isinstance(point, dict):
        return None
    x, y = finite_number(point.get("x")), finite_number(point.get("y"))
    return None if x is None or y is None else {"x": x, "y": y}


def clean_map(data: dict[str, Any]) -> dict[str, Any]:
    """map/json with nothing but finite numbers where the card draws from it: the outlines' points and the docks'
    places. A point or a dock that has something else is left out, the card writes them into its svg"""
    areas = []
    for area in data["areas"]:
        if not isinstance(area, dict):
            continue
        outline = area.get("outline")
        points = [_point(point) for point in (outline if isinstance(outline, list) else [])]
        areas.append({**area, "outline": [point for point in points if point is not None]})
    stations = []
    found = data.get("docking_stations")
    for station in found if isinstance(found, list) else []:
        if not isinstance(station, dict):
            continue
        position = _point(station.get("position"))
        heading = finite_number(station.get("heading", 0.0))
        if position is not None and heading is not None:
            stations.append({**station, "position": position, "heading": heading})
    return {**data, "areas": areas, "docking_stations": stations}


def _value(payload: bytes | bytearray | str) -> float | str | None:
    """A sensor's value: a number, or its text. None for a number that isn't one (nan, inf)."""
    text = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    try:
        value = float(text)
    except ValueError:
        return text.strip()
    return value if math.isfinite(value) else None


def _turned_down(err: aiomqtt.MqttError) -> bool:
    """Whether the broker turned the username and password down."""
    return isinstance(err, aiomqtt.MqttCodeError) and getattr(err.rc, "value", err.rc) in _AUTH_CODES


def _drop_unsent(client: aiomqtt.Client) -> None:
    """Ends the connection with what's still unsent on it: closed as usual, the system would deliver it even minutes
    later, as soon as the network is back."""
    with suppress(OSError, AttributeError):
        sock = client._client.socket()
        # behind paho's wrapper for websockets
        sock = getattr(sock, "_socket", sock)
        if not isinstance(sock, socket.socket):
            return
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        # paho reads the end of the connection and closes it. not the encrypted socket's own shutdown, what's sent
        # after that would go out unencrypted
        socket.socket.shutdown(sock, socket.SHUT_RD)


def _client(
    host: str,
    port: int,
    username: str | None,
    password: str | None,
    timeout: float,
    identifier: str | None = None,
    context: doors.PinnedContext | None = None,
    keepalive: int = 60,
) -> aiomqtt.Client:
    """context: port is the mower's encrypted door, and only behind the key it goes by. keepalive is also how long
    paho waits for each step of the encryption."""
    return aiomqtt.Client(
        host,
        port,
        username=username or None,
        password=password or None,
        timeout=timeout,
        identifier=identifier,
        keepalive=keepalive,
        transport="tcp" if context is None else "websockets",
        websocket_path=None if context is None else doors.PATH,
        tls_context=context,
    )


class _Connection:
    """One of _client's, closed whatever happens: aiomqtt leaves one open that's cancelled while it still connects, in
    a thread that goes on. It's waited for in the background then and closed."""

    _late: ClassVar[set[asyncio.Task[Any]]] = set()

    def __init__(self, client: aiomqtt.Client) -> None:
        self._client = client

    async def __aenter__(self) -> aiomqtt.Client:
        connecting = asyncio.ensure_future(self._client.__aenter__())
        try:
            # not cancelled with whoever waits
            await asyncio.wait({connecting})
        except asyncio.CancelledError:
            late = asyncio.get_running_loop().create_task(self._close(connecting))
            self._late.add(late)
            late.add_done_callback(self._late.discard)
            raise
        return connecting.result()

    async def _close(self, connecting: asyncio.Future[aiomqtt.Client]) -> None:
        with suppress(Exception):
            await connecting
            await self._client.__aexit__(None, None, None)

    async def __aexit__(self, *why: object) -> bool | None:
        return await self._client.__aexit__(*why)


def _way(port: int, door: Door | None, patience: int = DOOR_KEEPALIVE) -> tuple[int, dict[str, Any]]:
    """The port to connect to and what _client needs besides: the door's when there's one. patience: how long each
    step of the encryption may take (s)."""
    return (port, {}) if door is None else (door.port, {"context": doors.pinned(door.pin), "keepalive": patience})


async def async_find_door(host: str, port: int, username: str, keys: Sequence[str], prefix: str) -> Door | None:
    """Asks the mower for its encrypted door, without a login: no key goes out. None when it has none. Raises
    CannotConnect without an answer, NotTheMower when whoever answers knows none of keys."""
    prefix = normalize_prefix(prefix)
    name = f"mowbite-ha-{uuid.uuid4().hex}"
    nonce = doors.new_nonce()
    mower_id: str | None = None
    request = {"jsonrpc": "2.0", "method": "auth.mower_proof", "params": {"user": username, "nonce": nonce}}
    try:
        async with asyncio.timeout(HOST_ANSWER), _Connection(_client(host, port, None, None, HOST_ANSWER, identifier=name)) as client:
            await client.subscribe(f"{prefix}{TOPIC_RESPONSE}{name}")
            await client.subscribe(prefix + TOPIC_LOGIN)
            async for message in client.messages:
                data = _json(message.payload)
                if not isinstance(data, dict):
                    continue
                if str(message.topic) == prefix + TOPIC_LOGIN:
                    if mower_id is None and doors.is_mower_id(data.get("mower_id")):
                        mower_id = data["mower_id"]
                        await client.publish(
                            prefix + TOPIC_REQUEST, json.dumps({**request, "id": uuid.uuid4().hex, "client": name})
                        )
                elif mower_id is not None:
                    if isinstance(error := data.get("error"), dict):
                        # from before Home Assistant could ask that, and so from before the door. it can't prove it
                        if error.get("code") in (-32601, -32602):
                            return None
                        raise CannotConnect
                    return doors.vouched(data.get("result"), keys, mower_id, username, nonce)
    except (aiomqtt.MqttError, TimeoutError) as err:
        raise CannotConnect from err
    raise CannotConnect


async def async_enter(host: str, door: Door, username: str, password: str) -> None:
    """Logs in once over the door. Raises WrongKey, InvalidAuth or CannotConnect."""
    port, extra = _way(0, door, HOST_ANSWER)
    try:
        async with asyncio.timeout(HOST_ANSWER):
            async with _Connection(_client(host, port, username, password, HOST_ANSWER, **extra)):
                pass
    except (aiomqtt.MqttError, TimeoutError) as err:
        if extra["context"].wrong_key:
            raise WrongKey from err
        raise (InvalidAuth if isinstance(err, aiomqtt.MqttError) and _turned_down(err) else CannotConnect) from err


async def async_renew_key(host: str, door: Door, username: str, password: str, key: str, prefix: str) -> None:
    """Gives the mower a new key for this login, only over the door. Raises RpcError when it doesn't take it, else
    CannotConnect: it may have it then all the same."""
    name = f"mowbite-ha-{uuid.uuid4().hex}"
    request = {
        "jsonrpc": "2.0",
        "method": "auth.rekey",
        "params": {"key_hash": doors.key_hash(key)},
        "id": uuid.uuid4().hex,
        "client": name,
    }
    port, extra = _way(0, door, HOST_ANSWER)
    prefix = normalize_prefix(prefix)
    try:
        async with (
            asyncio.timeout(HOST_ANSWER),
            _Connection(_client(host, port, username, password, HOST_ANSWER, identifier=name, **extra)) as client,
        ):
            await client.subscribe(f"{prefix}{TOPIC_RESPONSE}{name}")
            await client.publish(f"{prefix}{TOPIC_DOOR_SESSION}{username}", json.dumps(request))
            async for message in client.messages:
                data = _json(message.payload)
                if isinstance(data, dict) and data.get("id") == request["id"]:
                    if "error" in data:
                        error = data["error"] if isinstance(data["error"], dict) else {}
                        raise RpcError(str(error.get("message")), error.get("code"), error.get("data"))
                    return
    except (aiomqtt.MqttError, TimeoutError) as err:
        raise CannotConnect from err
    raise CannotConnect


async def async_probe(
    host: str,
    port: int,
    username: str | None,
    password: str | None,
    prefix: str,
    timeout: float = 15,
    door: Door | None = None,
) -> None:
    """Connect once and wait for robot_state, raises when that doesn't work. door: over it and nothing else."""
    prefix = normalize_prefix(prefix)
    connected = False
    port, extra = _way(port, door)
    try:
        async with asyncio.timeout(timeout):
            async with _Connection(_client(host, port, username, password, timeout, **extra)) as client:
                connected = True
                await client.subscribe(prefix + TOPIC_STATE)
                await client.subscribe(prefix + TOPIC_LOGIN)
                async for message in client.messages:
                    data = _json(message.payload)
                    if not isinstance(data, dict):
                        continue
                    if str(message.topic) != prefix + TOPIC_LOGIN:
                        return
                    # MowBite OS takes the connection without a login, but then nothing else comes
                    if data.get("state") in LOGIN_ON and not username:
                        raise InvalidAuth
    except aiomqtt.MqttError as err:
        if extra and extra["context"].wrong_key:
            raise WrongKey from err
        raise (InvalidAuth if _turned_down(err) else CannotConnect) from err
    except TimeoutError as err:
        raise (NoMower if connected else CannotConnect) from err


class Mower:
    """Keeps what the mower last said and sends it actions."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str | None,
        password: str | None,
        prefix: str,
        door: Door | None = None,
        renewed: bool = False,
        next_key: str | None = None,
    ) -> None:
        self.host = host
        # the encrypted door once it was reached by it: from then on the login goes nowhere else
        self.door = door
        # whether the key it logs in with never went out unencrypted
        self.renewed = renewed
        # the key to log in with from now on, kept before the mower gets it. the mower may have it or not until a
        # login with it worked
        self._next_key = next_key
        self._use_next = next_key is not None
        # keeps the next key, True once it's safely stored
        self.keep_key: Callable[[str], Awaitable[bool]] | None = None
        # until when the connection counts as there although it's dropped on purpose (monotonic)
        self._back_until = 0.0
        # since when the door it was reached by is shut although the mower has one (monotonic)
        self._shut_since: float | None = None
        # why the door is no way in anymore, DOOR_KEY or DOOR_GONE
        self.door_trouble: str | None = None
        # since when the mower says it has none anymore (monotonic)
        self._gone_since: float | None = None
        # it says it has one, not checked yet, and when to look at it next (monotonic)
        self.door_offered = False
        self._door_at = 0.0
        self._door_failed = 0
        self._tending: asyncio.Task[None] | None = None
        # ends the connection when it's moved to now
        self._leaving: asyncio.Timeout | None = None
        # until when a stop waits for a connection, and what ends the wait for the next attempt
        self._reach_until = 0.0
        self._wake = asyncio.Event()
        # when the last start went out
        self._started_at = -math.inf
        self._port = port
        self._username = username
        self._password = password
        self._prefix = normalize_prefix(prefix)
        self._client: aiomqtt.Client | None = None
        self._connected = False
        # when the broker took the connection, unix seconds
        self._connected_time = 0.0
        self._state_at = 0.0
        self._was_available = False
        self.closed = False
        self.state: dict[str, Any] | None = None
        # how many robot_state came, and the current_state before the one it has now, None when it isn't sure
        self._states = 0
        self._state_before: str | None = None
        # it was idle since robot_state last changed its state, only an event told
        self._was_idle = False
        # the stop still being watched, and what whoever asked for it waits on: what to raise, None once it stopped
        self._stopping: asyncio.Task[None] | None = None
        self._stop_answer: asyncio.Future[type[Exception] | None] | None = None
        # whether one of the stops being watched went out, or may have
        self._stop_went = False
        # how many stops were asked for, whoever starts it after a wait looks whether one came meanwhile
        self.stops = 0
        # OpenMower with params.set (planning sets it), and its automatic mode, None until params/json came
        self.takes_pause = False
        self.automatic_mode: float | None = None
        # a stop left it standing where OpenMower may set off by itself, its own pause isn't set yet
        self._pause_due = False
        # it docked, only an event told so far that it's no longer on its way home
        self._docked = False
        # only an undocking nobody saw may have been stopped by it
        self._pause_unsure = False
        self._pausing: asyncio.Task[None] | None = None
        # when robot_state last came, unix seconds
        self.state_time: float | None = None
        # action id -> enabled, None until actions/json came
        self.actions: dict[str, bool] | None = None
        # the sensors that still come, and when each came last (monotonic)
        self.sensors: dict[str, float | str] = {}
        self._sensor_at: dict[str, float] = {}
        # what xbot_monitoring says about each sensor: name, kind, limits
        self.sensor_infos: dict[str, dict[str, Any]] = {}
        # the newest STATE event (since when the state holds) and the area being mowed, from the events
        self.last_state_event: dict[str, Any] | None = None
        self.area: str | None = None
        self.area_id: str | None = None
        # the job that area's AREA event was of
        self._area_job: str | None = None
        # the areas each job got to, from the AREA events (the job's own id from position/json)
        self.job_areas: dict[str, list[str]] = {}
        # where the mower is, from position/json: x, y, heading and its job and blades
        self.position: dict[str, Any] | None = None
        self._position_at = 0.0
        self.map: dict[str, Any] | None = None
        self.map_version = 0
        # of the parameters only what's needed: the gps datum (for the sun times), how accurate a position mower_logic
        # takes and automatic_mode above. the rest stays out, ntrip logins are in there
        self.datum: dict[str, float] | None = None
        self.max_position_accuracy: float | None = None
        self.track = Track()
        self._rpc: dict[str, asyncio.Future[Any]] = {}
        self._seeding: asyncio.Task[None] | None = None
        self._seeded: str | None = None
        self._listeners: dict[str, list[Callable[[], None]]] = {}
        self._event_listeners: list[Callable[[dict[str, Any]], None]] = []
        # called on anything the mower says, for the card
        self._change_listeners: list[Callable[[], None]] = []
        # the same event twice (a second subscription, a broker resending) would be a second push
        self._seen: deque[str] = deque(maxlen=200)
        # MowBite OS with another break level of its interface than this integration speaks (planning sets it)
        # whether MowBite OS speaks another level of its interface, None while a mower that has said it once hasn't
        # said it again since connecting
        self.misfit: bool | None = False
        # the emergency stop that's on as listeners were told, None without one, and when (monotonic)
        self.emergency_event: dict[str, Any] | None = None
        self._emergency_at = 0.0
        # the reason mower_logic gave for a stop robot_state hasn't shown yet, and when (monotonic)
        self._emergency_reason: tuple[str | int, float] | None = None
        # the login's state as MowBite OS last told it, None from a mower that has none
        self.login: str | None = None
        # whether it takes an emergency stop on TOPIC_STOP, told with the login's state, None until then
        self.takes_stop: bool | None = None
        self._emergency_stops: set[asyncio.Task[None]] = set()
        self._stop_ways: set[asyncio.Task[None]] = set()
        # the broker turned the username and password down the last time it was connected to
        self._login_refused = False
        self._refusals = 0
        # whether this connection made its call on the session topic yet (_show_up)
        self._shown_up = False
        self._showing: asyncio.Task[None] | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def login_needed(self) -> bool:
        """Whether only a login of Home Assistant's own lets it in: the broker took the connection, but without one
        nothing comes, or it turned the login down, or the encrypted door is no way in anymore."""
        return (
            self._login_refused or self.door_trouble is not None or (self.login in LOGIN_ON and not self._username)
        )

    @property
    def password(self) -> str | None:
        return self._password

    @property
    def door_shut(self) -> bool:
        """Whether the encrypted door has been shut for a while although the mower is there and has one."""
        return self._shut_since is not None and time.monotonic() - self._shut_since >= DOOR_SHUT_AFTER

    @property
    def door_unused(self) -> bool:
        """Whether the mower has an encrypted door, but it can't be reached by it."""
        return self.door is None and self.door_offered and self._door_failed > 1

    @property
    def can_emergency_stop(self) -> bool:
        """False only when the mower is there and doesn't take one. Without a connection it may still get there, over
        one of its own, and otherwise it has to fail for all to see: Home Assistant drops what goes to an unavailable
        entity without a word."""
        return not (self._connected and self.takes_stop is False)

    @property
    def _coming_back(self) -> bool:
        """Whether it dropped the connection on purpose a moment ago."""
        return time.monotonic() < self._back_until

    @property
    def _reaching(self) -> bool:
        """Whether a stop waits for a connection: one just coming back, or tried for because of it."""
        return self._coming_back or time.monotonic() < self._reach_until

    @property
    def available(self) -> bool:
        return (
            (self._connected or self._coming_back)
            and self.state is not None
            and time.monotonic() - self._state_at < STALE_AFTER
        )

    @property
    def pose(self) -> dict[str, Any]:
        """robot_state's pose, empty without one."""
        pose = (self.state or {}).get("pose")
        return pose if isinstance(pose, dict) else {}

    @property
    def idle_drive(self) -> str | None:
        """What the mower drives for while its state is IDLE (one of IDLE_DRIVES), None when it doesn't."""
        state = self.state or {}
        doing = state.get("current_sub_state")
        if state.get("current_state") != "IDLE" or not isinstance(doing, str) or doing.lower() not in IDLE_DRIVES:
            return None
        return doing.lower()

    @property
    def waits_for_plan(self) -> bool:
        """Whether the job stands until the planner has the plan of its area (MowBite OS)."""
        state = self.state or {}
        return state.get("current_state") == "MOWING" and state.get("current_sub_state") == "PLANNING"

    @property
    def idle(self) -> bool:
        """Whether it does nothing: also a current_sub_state this integration doesn't know is something it does."""
        state = self.state or {}
        return state.get("current_state") == "IDLE" and not state.get("current_sub_state")

    @property
    def backing_out(self) -> bool:
        """Whether it leaves the dock only to try docking again: it's still on its way home."""
        return (self.state or {}).get("current_state") == "UNDOCKING" and self._state_before == "DOCKING"

    @property
    def live_position(self) -> dict[str, Any] | None:
        """Where position/json last put the mower, None once it stopped coming: robot_state's pose is newer then."""
        if self.position is None or time.monotonic() - self._position_at >= STALE_AFTER:
            return None
        return self.position

    def add_listener(self, key: str, listener: Callable[[], None]) -> Callable[[], None]:
        """Called when that key changes or the mower comes or goes, returns how to stop it."""
        self._listeners.setdefault(key, []).append(listener)
        return lambda: self._listeners[key].remove(listener)

    def add_event_listener(self, listener: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Called once with each new event, in the order they came."""
        self._event_listeners.append(listener)
        return lambda: self._event_listeners.remove(listener)

    def add_change_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Called whenever anything changes, the mower comes or goes or the entry is unloaded."""
        self._change_listeners.append(listener)
        return lambda: self._change_listeners.remove(listener)

    def notify(self, key: str) -> None:
        """Tells whoever listens to that key, for what's kept next to the mower (plans, the app's status)."""
        self._notify(key)

    def close(self) -> None:
        """The entry is going away, whoever still listens has to look for the new one."""
        self.closed = True
        if self._seeding is not None:
            self._seeding.cancel()
        if self._tending is not None:
            self._tending.cancel()
        self._drop_stop(CannotConnect)
        self._changed()

    def action_enabled(self, action_id: str) -> bool | None:
        """Whether the mower offers that action right now, None while that isn't known yet."""
        if self.actions is None:
            return None
        return self.actions.get(action_id, False)

    def refusal(self, action_id: str) -> str | None:
        """Why that action isn't sent right now, as the key of its message, None when it may go out.

        The mower still offers start while its emergency stop is on, so that is checked here, for everything that
        sends an action: the entities, the card and automations
        """
        if action_id in STOPPING and not self.closed:
            # without a connection it's tried for (async_stop)
            return None
        if not self._connected:
            return "not_connected"
        if action_id in HELD_ON_MISFIT:
            if self.misfit:
                return "api_mismatch"
            if self.misfit is None or not self.available or time.monotonic() - self._state_at >= FRESH_FOR_MOVING:
                return "action_unavailable"
        enabled = self.action_enabled(action_id)
        if enabled is False:
            return "action_unavailable"
        if action_id in MOVING:
            if (self.state or {}).get("emergency"):
                return "emergency_active"
            if enabled is None:
                return "action_unavailable"
        return None

    async def async_action(self, action_id: str) -> None:
        if self._client is None or not self._connected:
            raise CannotConnect
        # so it can be told later what Home Assistant sent, MQTT doesn't say who sent an action
        _LOGGER.info("Sending %s to %s", action_id, self.host)
        if action_id not in HELD_ON_MISFIT:
            await self._client.publish(self._prefix + TOPIC_ACTION, action_id)
            return
        stops = self.stops
        client = self._client
        if action_id in MOVING:
            self._started_at = time.monotonic()
        try:
            await client.publish(self._prefix + TOPIC_ACTION, action_id, qos=1, timeout=START_CONFIRM)
        except aiomqtt.MqttError as err:
            _LOGGER.warning("%s didn't confirm %s", self.host, action_id)
            _drop_unsent(client)
            raise NotStarted from err
        except asyncio.CancelledError:
            # nobody waits for it any more, an automation that starts over say
            _drop_unsent(client)
            raise
        # a stop asked for since then came after the start
        if action_id in MOVING and self.stops == stops:
            self._drop_stop(NotStopped)

    async def async_stop(self, action_id: str) -> None:
        """Pauses (ACTION_PAUSE) or goes home (ACTION_HOME) from whatever the mower does: while it leaves the dock,
        docks or drives for something else it stops where it is. Returns once robot_state shows it. Raises
        CannotConnect, or NotStopped after STOP_ANSWER or when a start was sent instead (NotHeld when it only may set
        off again); without an answer the stop is watched on, up to STOP_WATCH. A second one takes over, both hear how
        that one ends."""
        self.stops += 1
        # one taken over may have gone out, without a connection only if it did before
        self._stop_went = self._stopping is not None and (self._stop_went or self._connected)
        if not self._connected:
            self._reach_until = time.monotonic() + STOP_REACH
            self._wake.set()
        if self._stopping is not None:
            self._stopping.cancel()
        if self._stop_answer is None or self._stop_answer.done():
            self._stop_answer = asyncio.get_running_loop().create_future()
        answer = self._stop_answer
        # not cancelled with whoever asked, an automation that starts over say
        self._stopping = asyncio.get_running_loop().create_task(self._keep_stopping(action_id, answer))
        done, _ = await asyncio.wait({answer}, timeout=STOP_ANSWER)
        if done:
            failed = answer.result()
        elif not self._stop_went:
            failed = CannotConnect
        else:
            failed = NotHeld if self._pause_due and self._fresh and self.idle else NotStopped
        if failed is not None:
            raise failed

    async def async_emergency_stop(self) -> bool:
        """Stops the mower like STOP at the mower: it stays stopped until its emergency stop is reset. One at rest
        only says so and may set off later. Returns once the mower answered either, True when it's held, else raises
        NotConfirmed."""
        self.stops += 1
        _LOGGER.info("Sending an emergency stop to %s", self.host)
        # not cancelled with whoever asked, an automation that starts over say
        task = asyncio.get_running_loop().create_task(self._emergency_stop())
        self._emergency_stops.add(task)

        def done(ended: asyncio.Task[bool]) -> None:
            self._emergency_stops.discard(ended)
            if not ended.cancelled() and (err := ended.exception()) is not None:
                _LOGGER.warning("%s didn't confirm the emergency stop: %s", self.host, err.__cause__ or err)

        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _emergency_stop(self) -> bool:
        async def send_here() -> None:
            # any text stops, over the connection that's there it's the fastest
            if self._client is not None:
                with suppress(Exception):
                    await self._client.publish(self._prefix + TOPIC_STOP, "{}")

        # that connection may be stuck, the answer isn't held up by it
        here = asyncio.get_running_loop().create_task(send_here())
        try:
            return await self._confirmed_stop()
        finally:
            here.cancel()

    async def _confirmed_stop(self) -> bool:
        """Sends it over a connection of its own until the mower answers. Without a login, so one the mower turns down
        doesn't matter, and with a client id made up for it: the broker hands the answer only to that one. Another
        broker may take nobody without a login, there it goes with Home Assistant's. To a mower with an encrypted door
        it goes over the door as well, both at once and neither with the login: one that hangs holds up nothing. Whether
        it's held, False when it was at rest."""
        loop = asyncio.get_running_loop()
        # the way the mower answered on and whether it's held, None once all of them gave up
        answered: asyncio.Future[tuple[asyncio.Task[None] | None, bool] | None] = loop.create_future()
        ways = [
            loop.create_task(self._stop_over(door, answered)) for door in ([None] if self.door is None else [None, self.door])
        ]
        left = set(ways)
        failed: list[BaseException] = []

        def ended(way: asyncio.Task[None]) -> None:
            self._stop_ways.discard(way)
            left.discard(way)
            if not way.cancelled() and (err := way.exception()) is not None:
                failed.append(err)
            if not left and not answered.done():
                answered.set_result(None)

        for way in ways:
            self._stop_ways.add(way)
            way.add_done_callback(ended)
        heard = None
        try:
            heard = await answered
        finally:
            # the one it answered on closes its connection by itself, nobody waits for that
            for way in ways:
                if heard is None or way is not heard[0]:
                    way.cancel()
        if heard is None:
            raise NotConfirmed from (failed[0] if failed else None)
        return heard[1]

    async def _stop_over(
        self, door: Door | None, answered: asyncio.Future[tuple[asyncio.Task[None] | None, bool] | None]
    ) -> None:
        """_confirmed_stop over the door or without it, tells answered when the mower did. Raises why it didn't."""
        name = f"mowbite-ha-{uuid.uuid4().hex}"
        topic = self._prefix + TOPIC_STOP
        payload = json.dumps({"client": name})
        login: tuple[str | None, str | None] = (None, None)
        until = time.monotonic() + STOP_CONFIRM

        async def send(client: aiomqtt.Client) -> None:
            while True:
                with suppress(Exception):
                    await client.publish(topic, payload)
                await asyncio.sleep(STOP_RESEND)

        async def ask() -> None:
            port, extra = _way(self._port, door, STOP_CONNECT)
            async with _Connection(_client(self.host, port, *login, STOP_CONNECT, identifier=name, **extra)) as client:
                await client.subscribe(f"{topic}/response/{name}")
                sending = asyncio.get_running_loop().create_task(send(client))
                try:
                    async for message in client.messages:
                        data = _json(message.payload)
                        if isinstance(data, dict) and (data.get("stopped") is True or data.get("at_rest") is True):
                            # told before the connection is closed, one that can't be changes nothing
                            if not answered.done():
                                answered.set_result((asyncio.current_task(), data.get("stopped") is True))
                            return
                finally:
                    sending.cancel()
            raise aiomqtt.MqttError("the connection ended")

        failed: Exception | None = None
        try:
            async with asyncio.timeout(STOP_CONFIRM):
                # looked at here too: closing the connection can fail as the time runs out, and that ends only once
                while time.monotonic() < until:
                    try:
                        await ask()
                    except (aiomqtt.MqttError, OSError, RuntimeError, ValueError) as err:
                        failed = err
                    if answered.done():
                        return
                    # with a door the login never goes out this way
                    if self.door is None and isinstance(failed, aiomqtt.MqttError) and _turned_down(failed) and self._username:
                        login = (self._username, self._password) if login == (None, None) else (None, None)
                    # the broker may be starting anew, the mower turns its login on that way
                    await asyncio.sleep(STOP_RETRY)
        except TimeoutError as err:
            failed = failed or err
        if failed is not None and not answered.done():
            raise failed

    def _drop_stop(self, why: type[Exception]) -> None:
        """Whoever still waits for the stop hears that it didn't."""
        if self._stopping is not None:
            self._stopping.cancel()
            self._stopping = None
        self._drop_pause()
        if self._stop_answer is not None and not self._stop_answer.done():
            self._stop_answer.set_result(why)

    async def _keep_stopping(self, action_id: str, answer: asyncio.Future[type[Exception] | None]) -> None:
        """Sends what stops the mower in the state it's in, again for each other state and while it doesn't follow,
        until it stopped for STOP_HOLDS. The answer: None once it did, else what to raise. Once one went out, also of
        the stop it takes over from, another that can't be sent doesn't end it."""

        def tell(failed: type[Exception] | None) -> None:
            if not answer.done():
                answer.set_result(failed)

        came = asyncio.Event()
        unlisten = self.add_listener(KEY_STATE, came.set)
        # a pause ends its way home, unless it held the mower before: sent home after that it goes on
        held = False
        seen = self._states
        until = time.monotonic() + STOP_WATCH
        # what it was doing when a stop last went out and when, and since when it does that
        sent: tuple[Any, ...] | None = None
        sent_at = doing_since = 0.0
        stopped_since: float | None = None
        doing_before: tuple[Any, ...] | None = None
        try:
            while True:
                doing, now = self._doing(), time.monotonic()
                if doing != doing_before:
                    doing_before, doing_since = doing, now
                if doing != sent or (now - sent_at >= STOP_REPEAT and now - doing_since < STOP_ANSWER):
                    try:
                        await self._send_stop(action_id)
                        sent, sent_at = doing, now
                        self._stop_went = True
                    except CannotConnect:
                        # until one went out it waits only as long as a connection is tried for
                        if not self._stop_went and not self._reaching:
                            tell(CannotConnect)
                            return
                        sent = None
                if self._fresh and (self.state or {}).get("current_state") == "UNDOCKING":
                    # what comes after it counts, however long it takes
                    until = max(until, now + STOP_ANSWER)
                if now >= until:
                    _LOGGER.warning("%s doesn't show that it stopped", self.host)
                    tell(NotStopped)
                    return
                # as long as it's stopped nothing goes out
                while True:
                    with suppress(TimeoutError):
                        async with asyncio.timeout(STOP_REPEAT):
                            await came.wait()
                    came.clear()
                    if self._states == seen:
                        if stopped_since is not None and self._fresh:
                            continue
                        stopped_since = None
                        break
                    seen = self._states
                    stopped = self._stopped(action_id, held)
                    held = held or (stopped and not self._homeward)
                    if not stopped:
                        stopped_since = None
                        break
                    sent = doing_before = None
                    now = time.monotonic()
                    stopped_since = now if stopped_since is None else stopped_since
                    if (self._pause_unsure or self._docked) and (self.state or {}).get("is_charging"):
                        # it only stood in its dock or got there, there OpenMower goes on by itself as it did
                        self._drop_pause()
                    if now - stopped_since >= STOP_HOLDS:
                        if self._pause_due and self.idle:
                            self._set_pause()
                            if now < until:
                                continue
                            _LOGGER.warning("%s stopped but doesn't take its pause", self.host)
                            tell(NotHeld)
                            return
                        tell(None)
                        # out of the dock for another try it could still turn out to be mowing
                        if not self.backing_out:
                            return
        finally:
            unlisten()
            if self._stopping is asyncio.current_task():
                self._stopping = None
                self._drop_pause()

    def _set_pause(self) -> None:
        """Sets OpenMower's own pause, tried until it's set or the stop is over."""
        if self._pausing is None or self._pausing.done():
            self._pausing = asyncio.get_running_loop().create_task(self._keep_pausing())

    def _drop_pause(self) -> None:
        self._pause_due = self._pause_unsure = False
        if self._pausing is not None:
            self._pausing.cancel()
            self._pausing = None

    async def _keep_pausing(self) -> None:
        # mowing or paused in its job OpenMower would go home on it
        while self._pause_due and self._fresh and (self.state or {}).get("current_state") in PAUSE_STATES:
            try:
                taken = await self.async_rpc(RPC_SET_PARAMS, {"params": {PARAM_PAUSE: True}}, STOP_CALL_TIMEOUT)
                if isinstance(taken, dict) and taken.get(PARAM_PAUSE) is True:
                    self._pause_due = False
                    return
                _LOGGER.debug("%s didn't take its pause: %s", self.host, taken)
            except (RpcError, CannotConnect, TimeoutError, aiomqtt.MqttError) as err:
                _LOGGER.debug("%s didn't take its pause: %s", self.host, err)
            await asyncio.sleep(STOP_REPEAT)

    @property
    def _fresh(self) -> bool:
        return self.state is not None and time.monotonic() - self._state_at < FRESH_FOR_MOVING

    @property
    def _homeward(self) -> bool:
        return (self.state or {}).get("current_state") == "DOCKING" or self.backing_out

    def _doing(self) -> tuple[Any, ...]:
        """What a stop depends on: another one of these takes another stop, or the same one again."""
        state = self.state or {}
        current = state.get("current_state")
        return self._client, self._fresh, current, state.get("current_sub_state") if current == "IDLE" else None

    @property
    def _goes_on(self) -> bool:
        """Paused, but it mows on by itself once what it waits for is over. A pause by hand on top is told instead."""
        reason = (self.state or {}).get("pause_reason")
        return isinstance(reason, str) and reason in PAUSE_ENDS

    def _stopped(self, action_id: str, held: bool) -> bool:
        """Whether the mower does what that stop is for, held: it stood still for it before."""
        if self.idle:
            return time.monotonic() - self._started_at >= START_TAKES
        state = self.state or {}
        current = state.get("current_state")
        # driven by hand MowBite OS only takes the blade back
        if current == "MANUAL_MOWING":
            return state.get("blade_running") == 0
        if action_id == ACTION_PAUSE:
            return (current == "PAUSED" and not self._goes_on) or (self._homeward and held)
        return self._homeward

    async def _send_stop(self, action_id: str) -> None:
        """The one the mower takes in the state it's in, the others it would drop. Raises CannotConnect."""
        state = self.state or {}
        current, doing = state.get("current_state"), state.get("current_sub_state")
        action_ids = [action_id]
        if not self._fresh:
            # it may be mowing or on its way to, unless it was on its way home a moment ago
            if not (action_id == ACTION_HOME and self._homeward and time.monotonic() - self._state_at < HOMEWARD_FOR):
                action_ids.append(ACTION_ABORT_UNDOCKING)
        elif current == "UNDOCKING" and not (action_id == ACTION_HOME and self.backing_out):
            action_ids = [ACTION_ABORT_UNDOCKING]
        elif current == "DOCKING" and action_id == ACTION_PAUSE:
            action_ids = [ACTION_ABORT_DOCKING]
        elif current == "IDLE" and doing and doing not in STOP_CALLS:
            # MowBite OS ends finding its heading with this one, not with a pause
            action_ids = [ACTION_HOME]
        # either one leaves it standing on the lawn, unless it had docked already
        aborts = ACTION_ABORT_UNDOCKING in action_ids or (ACTION_ABORT_DOCKING in action_ids and not self._docked)
        if pauses := aborts and self.takes_pause and self.automatic_mode != 0:
            # also when sending fails, it may have gone out all the same
            seen = self._fresh or (current == "UNDOCKING" and time.monotonic() - self._state_at < HOMEWARD_FOR)
            self._pause_unsure = not seen and (self._pause_unsure or not self._pause_due)
            self._pause_due = True
        try:
            if self._fresh and current == "IDLE" and doing in STOP_CALLS:
                await self.async_rpc(STOP_CALLS[doing], None, STOP_CALL_TIMEOUT)
                return
            for stop in action_ids:
                await self.async_action(stop)
            if pauses:
                # after the stop, which goes out whatever becomes of the pause
                self._set_pause()
        except (RpcError, TimeoutError) as err:
            # robot_state shows whether it stopped all the same
            _LOGGER.debug("%s didn't take the stop: %s", self.host, err)
        except aiomqtt.MqttError as err:
            raise CannotConnect from err

    async def async_rpc(self, method: str, params: Any = None, timeout: float = RPC_TIMEOUT) -> Any:
        """Asks the mower over rpc/request, raises RpcError, CannotConnect or TimeoutError."""
        if self._client is None or not self._connected:
            raise CannotConnect
        request_id = uuid.uuid4().hex
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._rpc[request_id] = future
        try:
            # params are always an object, older MowBite OS hosts turn down anything else
            payload = {"jsonrpc": "2.0", "method": method, "params": params if isinstance(params, dict) else {}, "id": request_id}
            await self._client.publish(self._prefix + TOPIC_RPC_REQUEST, json.dumps(payload))
            async with asyncio.timeout(timeout):
                return await future
        finally:
            self._rpc.pop(request_id, None)

    async def async_ask(self, method: str, params: Any = None, timeout: float = RPC_TIMEOUT) -> Any:
        """async_rpc for what's asked in the background: None when the mower doesn't answer, logged."""
        try:
            return await self.async_rpc(method, params, timeout)
        except (RpcError, CannotConnect, TimeoutError, aiomqtt.MqttError) as err:
            _LOGGER.debug("%s didn't answer %s: %s", self.host, method, err)
            return None

    def _seed(self, job_id: str) -> None:
        """The track of a job that was running before Home Assistant came, once per job (OpenMower 1.3 and newer)."""
        self._seeded = job_id
        if self._seeding is not None and not self._seeding.done():
            self._seeding.cancel()

        async def seed() -> None:
            try:
                result = await self.async_rpc("position.history", {"job_id": job_id})
            except (RpcError, CannotConnect, TimeoutError, aiomqtt.MqttError) as err:
                _LOGGER.debug("No track history for job %s: %s", job_id, err)
                return
            self.track.seed(job_id, _history(result))
            self._changed()

        try:
            self._seeding = asyncio.get_running_loop().create_task(seed())
        except RuntimeError:
            # no event loop (handled outside of one, in a test): nothing to ask
            self._seeding = None

    def _show_up(self) -> None:
        """Once a connection with a login of its own: one call on its session topic, MowBite OS counts Home Assistant
        as seen by such a call (last_seen in the app), not by the connection. The answer lists every access by name,
        it goes to a client id made up for it that nobody reads."""
        client = self._client
        if self._shown_up or client is None or not self._username or self.login not in LOGIN_ON:
            return
        self._shown_up = True
        # over the door it also says that it checks the mower's key
        session, method, params = (
            (TOPIC_SESSION, "auth.devices", {})
            if self.door is None
            else (TOPIC_DOOR_SESSION, "auth.link", {"kind": "pinned"})
        )
        topic = f"{self._prefix}{session}{self._username}"
        payload = json.dumps(
            {"jsonrpc": "2.0", "method": method, "params": params, "id": uuid.uuid4().hex, "client": uuid.uuid4().hex}
        )

        async def publish() -> None:
            try:
                await client.publish(topic, payload)
            except aiomqtt.MqttError as err:
                _LOGGER.debug("Can't make the session call at %s: %s", self.host, err)

        try:
            self._showing = asyncio.get_running_loop().create_task(publish())
        except RuntimeError:
            # no event loop (handled outside of one, in a test): nothing to send
            self._showing = None

    def check(self) -> None:
        """Tells everyone when the mower went quiet, robot_state stopping doesn't do that on its own. A sensor that
        stopped coming is dropped: its last value says nothing about now, a charge voltage from an hour ago would
        keep the mower in its dock"""
        if self.available != self._was_available:
            self._notify_all()
        now = time.monotonic()
        for sensor_id in [s for s, at in self._sensor_at.items() if now - at >= STALE_AFTER]:
            del self._sensor_at[sensor_id]
            del self.sensors[sensor_id]
            self._notify(f"sensor:{sensor_id}")
        self._tend()

    @property
    def _keys(self) -> list[str]:
        return [key for key in (self._next_key, self._password) if key]

    def _tend(self) -> None:
        """Moves to the mower's encrypted door, then renews the key that went out unencrypted before. Both interrupt
        the connection for a moment, so only while the mower does nothing and nobody waits for it."""
        if self._tending is not None and not self._tending.done():
            return
        if not self._username or not self._keys or time.monotonic() < self._door_at or not self._quiet():
            return
        if self.door is None:
            if not self.door_offered or not doors.ACCOUNT.fullmatch(self._username):
                return
            work = self._move_to_door()
        elif not self.renewed:
            work = self._renew_key(self.door)
        else:
            return
        self._door_at = time.monotonic() + DOOR_AGAIN
        self._tending = asyncio.get_running_loop().create_task(self._tended(work))

    async def _tended(self, work: Awaitable[None]) -> None:
        try:
            await work
        except Exception:
            _LOGGER.exception("Something went wrong with the encrypted connection to %s", self.host)

    def _quiet(self) -> bool:
        return (
            self._connected
            and self.available
            and self.idle
            and self._stopping is None
            and not self._emergency_stops
            and not self._rpc
        )

    def _leave(self) -> None:
        """Ends the connection, a new one follows right away."""
        if self._leaving is not None:
            self._back_until = time.monotonic() + BACK_WITHIN
            self._leaving.reschedule(asyncio.get_running_loop().time())

    async def _move_to_door(self) -> None:
        username, password = self._username or "", self._password or ""
        try:
            door = await async_find_door(self.host, self._port, username, self._keys, self._prefix)
            if door is None:
                # its status says otherwise
                raise NotTheMower
            await async_enter(self.host, door, username, password)
        except (CannotConnect, InvalidAuth, NotTheMower, WrongKey) as err:
            _LOGGER.info("The encrypted connection to %s doesn't work: %s", self.host, type(err).__name__)
            self._door_failed += 1
            self._notify(KEY_DOOR)
            return
        if not self._quiet():
            # it set off meanwhile, that comes first
            self._door_at = 0.0
            return
        self.door = door
        self._door_failed = 0
        # the key is renewed next, as soon as the new connection is up
        self._door_at = 0.0
        _LOGGER.info("The connection to %s is encrypted from now on", self.host)
        self._notify(KEY_ACCESS)
        self._notify(KEY_DOOR)
        self._leave()

    async def _renew_key(self, door: Door) -> None:
        """The old key may have been read along. The new one is stored before the mower gets it, and the old one stays
        until a login with the new one worked: no answer doesn't say whether the mower has it."""
        if self._next_key is None:
            key = doors.new_key()
            if self.keep_key is None or not await self.keep_key(key):
                _LOGGER.warning("The new key for %s couldn't be stored, the old one stays", self.host)
                return
            self._next_key = key
        if not self._quiet():
            self._door_at = 0.0
            return
        connection = self._client
        try:
            await async_renew_key(self.host, door, self._username or "", self._password or "", self._next_key, self._prefix)
        except RpcError as err:
            _LOGGER.warning("%s doesn't take a new key: %s", self.host, err)
            return
        except CannotConnect:
            _LOGGER.debug("No answer about the new key from %s", self.host)
        # let in with it meanwhile, it's the login's key already
        self._use_next = self._next_key is not None
        if self._client is connection:
            self._back_until = time.monotonic() + BACK_WITHIN
        await asyncio.sleep(REKEY_DROP)
        while self._client is connection and not self._quiet():
            # it set off meanwhile, that comes first
            await asyncio.sleep(REKEY_DROP)
        if self._client is connection:
            self._leave()

    def _let_in(self, password: str | None) -> None:
        """The mower took the login with password, if that's the next key it's the one from now on."""
        self._login_refused = False
        self._refusals = 0
        self.door_trouble = None
        self._gone_since = self._shut_since = None
        self._back_until = 0.0
        if self._next_key is not None and password == self._next_key:
            self._password, self._next_key, self._use_next = self._next_key, None, False
            self.renewed = True
            _LOGGER.info("Home Assistant has a new key at %s", self.host)
            self._notify(KEY_ACCESS)

    def _refused(self, password: str | None) -> bool:
        """The mower turned the login with password down. With two keys the other one is next, True when it's to be
        tried right away."""
        if self._next_key is not None:
            self._use_next = password != self._next_key
            self._refusals += 1
            if self._refusals < REFUSALS:
                return self._refusals % 2 == 1
        if not self._login_refused:
            self._login_refused = True
            self._notify(KEY_LOGIN)
        return False

    async def _look_for_door(self, wrong_key: bool) -> None:
        """The door it was reached by isn't open: whether it has another key now, or the mower none anymore. A mower
        that's off or starting is neither."""
        trouble = DOOR_KEY if wrong_key else None
        if not wrong_key:
            try:
                door = await async_find_door(self.host, self._port, self._username or "", self._keys, self._prefix)
            except Exception as err:  # noqa: BLE001 - whatever it is, it doesn't say that there's none
                _LOGGER.debug("%s doesn't say whether it has an encrypted door: %r", self.host, err)
                self._gone_since = self._shut_since = None
                self._notify(KEY_DOOR)
                return
            now = time.monotonic()
            if door is not None:
                self._gone_since = None
                if self._shut_since is None:
                    self._shut_since = now
                # only the way to it, with another key it isn't the same door
                if self.door is not None and door.pin == self.door.pin and door != self.door:
                    self.door = door
                    self._notify(KEY_ACCESS)
                self._notify(KEY_DOOR)
                return
            self._shut_since = None
            self._notify(KEY_DOOR)
            if self._gone_since is None:
                self._gone_since = now
            if now - self._gone_since < DOOR_GONE_AFTER:
                return
            trouble = DOOR_GONE
        else:
            self._shut_since = None
            self._notify(KEY_DOOR)
        if trouble != self.door_trouble:
            self.door_trouble = trouble
            self._notify(KEY_LOGIN)

    async def run(self) -> None:
        """Stays connected until cancelled."""
        delay = RECONNECT_MIN
        while True:
            # whether to be back right away, and whether the login was turned down
            soon = refused = False
            port, extra = _way(self._port, self.door)
            password = (self._next_key if self._use_next else None) or self._password
            try:
                async with (
                    asyncio.timeout(None) as self._leaving,
                    _Connection(_client(self.host, port, self._username, password, 10, **extra)) as client,
                ):
                    for topic in (
                        TOPIC_STATE,
                        TOPIC_ACTIONS,
                        TOPIC_SENSOR_INFOS,
                        TOPIC_SENSORS,
                        TOPIC_EVENTS,
                        TOPIC_POSITION,
                        TOPIC_MAP,
                        TOPIC_PARAMS,
                        TOPIC_RPC_RESPONSE,
                        TOPIC_LOGIN,
                    ):
                        await client.subscribe(self._prefix + topic)
                    self._client = client
                    self._connected = True
                    self._connected_time = time.time()
                    self._let_in(password)
                    self._shown_up = False
                    # the broker keeps what the mower says about it, it comes anew right after this
                    self.takes_stop = None
                    self._notify_all()
                    delay = RECONNECT_MIN
                    _LOGGER.debug("Connected to %s", self.host)
                    async for message in client.messages:
                        try:
                            self.handle(str(message.topic), message.payload, bool(message.retain))
                        except Exception:
                            # one message it can't make sense of doesn't end the connection
                            _LOGGER.exception("Can't handle a message from %s on %s", self.host, message.topic)
            except aiomqtt.MqttError as err:
                if self._connected:
                    _LOGGER.info("Lost the connection to %s: %s", self.host, err)
                else:
                    _LOGGER.debug("Can't connect to %s: %s", self.host, err)
                    # it stays turned down until it's let in again, a mower that's off meanwhile changes nothing
                    if _turned_down(err):
                        soon, refused = self._refused(password), True
                        # asked again and again it may lock Home Assistant out
                        self._reach_until = 0.0
                    elif extra:
                        await self._look_for_door(extra["context"].wrong_key)
            except TimeoutError:
                soon = self._leaving is not None and self._leaving.expired()
            except Exception:
                # whatever went wrong, the mower is connected to again
                _LOGGER.exception("The connection to %s ended unexpectedly", self.host)
            finally:
                was = self._connected
                self._leaving = None
                self._client = None
                self._connected = False
                # what it took before the connection went says nothing about now
                self.actions = None
                for future in self._rpc.values():
                    if not future.done():
                        future.set_exception(CannotConnect())
                if was:
                    self._notify_all()
            # the mower drops the connection when it has the next key, and a stop waits for it
            if soon or (was and self._use_next) or self._reaching or (self._stopping is not None and not refused):
                await self._nap(RECONNECT_SOON)
            elif not await self._nap(delay):
                delay = min(delay * 2, RECONNECT_MAX)

    async def _nap(self, delay: float) -> bool:
        """Waits before the next attempt to connect, True when a stop ended the wait."""
        self._wake.clear()
        with suppress(TimeoutError):
            async with asyncio.timeout(delay):
                return await self._wake.wait()
        return False

    def handle(self, topic: str, payload: bytes | bytearray | str, kept: bool = False) -> None:
        """One message from the broker, kept: one it kept from before and hands out on subscribing (retained)."""
        if not topic.startswith(self._prefix):
            return
        topic = topic[len(self._prefix) :]
        if topic == TOPIC_STATE:
            data = _json(payload)
            if not isinstance(data, dict):
                return
            before = self.state
            was, current = (before or {}).get("current_state"), data.get("current_state")
            # still docking after a gap it docks anew
            self._docked = self._docked and (current == "IDLE" or (current == was and self._fresh))
            if was != current:
                # after a gap it may have done something else in between, docked and left again takes longer than this
                self._state_before = was if self.available and not self._was_idle else None
                self._was_idle = False
            elif time.monotonic() - self._state_at >= HOMEWARD_FOR:
                # out of the dock again after a longer gap it needn't be the docking retry from before it
                self._state_before = None
            self.state = data
            self._states += 1
            self._state_at = time.monotonic()
            self.state_time = time.time()
            # an emergency stop comes as an EMERGENCY event only for mower_logic's own reasons, the stop button, a
            # lift or a bumper only show in robot_state. so robot_state is where an emergency starts and ends. one
            # that's on when the first robot_state comes is told too, nobody heard of it yet
            stopped = bool(data.get("emergency"))
            if stopped != bool((before or {}).get("emergency")):
                self._emergency(stopped)
            if not self._was_available:
                self._notify_all()
            else:
                self._notify(KEY_STATE)
        elif topic == TOPIC_ACTIONS:
            data = _json(payload)
            if not isinstance(data, list):
                return
            self.actions = {
                a["action_id"]: bool(a.get("enabled"))
                for a in data
                if isinstance(a, dict) and isinstance(a.get("action_id"), str)
            }
            self._notify(KEY_ACTIONS)
        elif topic == TOPIC_SENSOR_INFOS:
            data = _json(payload)
            if not isinstance(data, list):
                return
            self.sensor_infos = {
                i["sensor_id"]: i for i in data if isinstance(i, dict) and isinstance(i.get("sensor_id"), str)
            }
            self._changed()
        elif topic == TOPIC_EVENTS:
            data = _json(payload)
            for event in data if isinstance(data, list) else [data]:
                if isinstance(event, dict) and not (kept and self._before_connecting(event)):
                    self._event(event)
        elif topic == TOPIC_POSITION:
            data = _json(payload)
            if not isinstance(data, dict):
                return
            x, y = finite_number(data.get("x")), finite_number(data.get("y"))
            if x is None or y is None:
                return
            attributes = data.get("attributes")
            if not isinstance(attributes, dict):
                attributes = {}
            job_id = attributes.get("job_id")
            job_id = job_id if isinstance(job_id, str) else ""
            if job_id and self._area_job and job_id != self._area_job:
                # another job: the area the last one was on isn't this one's
                self.area = self.area_id = self._area_job = None
            self._position_at = time.monotonic()
            self.position = {
                "x": x,
                "y": y,
                "heading": finite_number(data.get("heading")) or 0.0,
                "blades": bool(attributes.get("blades")),
                "job_id": job_id,
            }
            self.track.add(x, y, bool(attributes.get("blades")), job_id)
            if job_id and job_id != self._seeded:
                self._seed(job_id)
            self._notify(KEY_POSITION)
        elif topic == TOPIC_MAP:
            data = _json(payload)
            if isinstance(data, dict) and isinstance(data.get("areas"), list):
                self.map = clean_map(data)
                self.map_version += 1
                self._changed()
        elif topic == TOPIC_PARAMS:
            data = _json(payload)
            if not isinstance(data, dict):
                return
            numbers = {k: n for k, v in data.items() if (n := finite_number(v)) is not None}
            # v2 keeps the datum under /ll/services/gps/, v1 under the gps driver (the app matches the key's end)
            lat = next((v for k, v in numbers.items() if k.endswith("/datum_lat")), None)
            lon = next((v for k, v in numbers.items() if k.endswith(("/datum_long", "/datum_lon"))), None)
            self.datum = {"lat": lat, "lon": lon} if lat is not None and lon is not None and (lat or lon) else None
            self.max_position_accuracy = numbers.get("/mower_logic/max_position_accuracy")
            self.automatic_mode = numbers.get(PARAM_AUTOMATIC)
            self._changed()
        elif topic == TOPIC_RPC_RESPONSE:
            data = _json(payload)
            if not isinstance(data, dict):
                return
            future = self._rpc.get(str(data.get("id")))
            if future is None or future.done():
                return
            if data.get("error") is not None:
                error = data["error"]
                code = error.get("code") if isinstance(error, dict) else None
                message = error.get("message") if isinstance(error, dict) else None
                details = error.get("data") if isinstance(error, dict) else None
                future.set_exception(RpcError(str(message or error), code if isinstance(code, int) else None, details))
            else:
                future.set_result(data.get("result"))
        elif topic == TOPIC_LOGIN:
            data = _json(payload)
            state = data.get("state") if isinstance(data, dict) else None
            login = state if isinstance(state, str) else None
            # nothing readable (the broker's copy is cleared while the mower changes its login) says nothing about it
            takes_stop = data.get("stop") is True if isinstance(data, dict) else None
            if takes_stop != self.takes_stop:
                self.takes_stop = takes_stop
                self._notify(KEY_STOP)
            if login != self.login:
                self.login = login
                self._notify(KEY_LOGIN)
            offered = isinstance(data, dict) and Door.read(data.get("tls")) is not None
            if offered != self.door_offered:
                self.door_offered = offered
                self._door_at = 0.0
                self._notify(KEY_DOOR)
            self._show_up()
        elif topic.startswith("sensors/") and topic.endswith("/data"):
            sensor_id = topic[len("sensors/") : -len("/data")]
            if (value := _value(payload)) is None:
                return
            self.sensors[sensor_id] = value
            self._sensor_at[sensor_id] = time.monotonic()
            self._notify(f"sensor:{sensor_id}")

    def _before_connecting(self, event: dict[str, Any]) -> bool:
        """Whether an event the broker kept is from clearly before this connection, or doesn't say from when: it was
        told then, yesterday's failed docking is no news after a restart. Only asked for kept ones, what comes live
        counts whatever its time says: a mower with a wrong clock would lose all its events"""
        t = finite_number(event.get("t"))
        return t is None or self._connected_time - t > KEPT_EVENT_WITHIN

    def _emergency(self, stopped: bool) -> None:
        """An emergency stop robot_state shows or doesn't show any more, with mower_logic's reason when it gave one."""
        event: dict[str, Any] = {"type": "EMERGENCY", "emergency": stopped, "t": self.state_time, "source": "robot_state"}
        told = self._emergency_reason
        self._emergency_reason = None
        # MowBite OS has the bits of its reasons in robot_state, OpenMower only in its EMERGENCY event
        bits = (self.state or {}).get("emergency_reason")
        if stopped and _emergency_code(bits):
            event["reason"] = bits
        elif stopped and told is not None and time.monotonic() - told[1] < EMERGENCY_REASON_WITHIN:
            event["reason"] = told[0]
        self.emergency_event = event if stopped else None
        self._emergency_at = time.monotonic()
        self._event(event)

    def _event(self, event: dict[str, Any]) -> None:
        if not isinstance(event.get("type"), str):
            return
        # the ones from events/json would be a second message for the same emergency stop, robot_state tells it. their
        # reason is kept for it
        if event["type"] == "EMERGENCY" and event.get("source") != "robot_state":
            reason = event.get("reason")
            if not event.get("emergency") or not _emergency_code(reason):
                return
            now = time.monotonic()
            told = self.emergency_event
            if told is not None and "reason" not in told and now - self._emergency_at < EMERGENCY_REASON_WITHIN:
                # the stop was told a moment ago without it: once more with it, it's still held back
                self.emergency_event = {**told, "reason": reason}
                self._event(self.emergency_event)
            elif told is None:
                self._emergency_reason = (reason, now)
            return
        if (
            event["type"] == "DOCKING"
            and event.get("reason") == PAUSE_REASON
            and (current := (self.state or {}).get("current_state")) in ("UNDOCKING", "DOCKING")
            and (self.last_state_event or {}).get("state") == current
        ):
            # with its pause set OpenMower says twice a second that it heads home until it stopped leaving the dock, along
            # a perimeter wire also until it's in it
            return
        event_id = event.get("id")
        if isinstance(event_id, str):
            if event_id in self._seen:
                return
            self._seen.append(event_id)
        if event["type"] == "STATE":
            self.last_state_event = event
            if event.get("state") == "IDLE" and (self.state or {}).get("current_state") != "IDLE":
                # OpenMower's robot_state comes once a second, a short idle between docking and leaving isn't in it
                self._was_idle, self._state_before = True, None
            if event.get("state") != "IDLE":
                self._docked = False
            if event.get("state") != "MOWING":
                # the next AREA event says where it mows then, until it comes robot_state's area counts
                self.area = self.area_id = None
        elif event["type"] == "DOCKED":
            self._docked = True
        elif event["type"] == "AREA":
            self.area = event.get("area_name") or None
            self.area_id = event.get("area_id") or None
            self._area_job = event["job_id"] if isinstance(event.get("job_id"), str) else None
            self.add_job_area(event.get("job_id"), self.area_id)
        for listener in list(self._event_listeners):
            self._call(listener, event)
        self._changed()

    def add_job_area(self, job_id: Any, area_id: str | None) -> None:
        """An area the job got to, from an AREA event now or one recorded before."""
        if not isinstance(job_id, str) or not job_id or not area_id:
            return
        areas = self.job_areas.setdefault(job_id, [])
        if area_id not in areas:
            areas.append(area_id)
        # only the newest jobs matter
        for old in list(self.job_areas)[:-5]:
            del self.job_areas[old]

    def _call(self, listener: Callable[..., None], *args: Any) -> None:
        """One listener, the others and the connection go on when it fails."""
        try:
            listener(*args)
        except Exception:
            _LOGGER.exception("A listener of %s failed", self.host)

    def _notify(self, key: str) -> None:
        for listener in list(self._listeners.get(key, ())):
            self._call(listener)
        self._changed()

    def _notify_all(self) -> None:
        self._was_available = self.available
        for listeners in list(self._listeners.values()):
            for listener in list(listeners):
                self._call(listener)
        self._changed()

    def _changed(self) -> None:
        for listener in list(self._change_listeners):
            self._call(listener)
