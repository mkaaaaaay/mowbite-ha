"""The mower's encrypted door: its key, the move to it, the login's new key."""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import hmac
import json
import re
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiomqtt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mowbite import _next_key_store
from custom_components.mowbite import door as doors
from custom_components.mowbite import mower as mower_module
from custom_components.mowbite.camera import mowers_address
from custom_components.mowbite.const import CONF_DOOR, CONF_PREFIX, DOMAIN
from custom_components.mowbite.diagnostics import async_get_config_entry_diagnostics
from custom_components.mowbite.door import Door, NotTheMower, WrongKey
from custom_components.mowbite.mower import (
    DOOR_GONE,
    DOOR_KEY,
    CannotConnect,
    InvalidAuth,
    Mower,
    NotConfirmed,
    RpcError,
    async_find_door,
)

from .conftest import ROBOT_STATE

# worked out by MowBite OS, its contract's own values
VECTORS = {
    "pin": "tx6tpyuhW8p70hobTkHIqp2_FLUeRqvkkmh5odjt-1o",
    "key": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8",
    "salt": "AAECAwQFBgcICQoL",
    "mower_id": "m-abcdefghij",
    "user": "d-abcdefghij",
    "nonce": "ICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8",
    "tls_proof": "Bijen4Ydj9NP6btkXQefYlwmo112IeNHySpMIZN7sew",
    "tls_proof_none": "m5m1G1yefKGA8LTMDu0p3L3yavNlpmt6-XzknEUsQi8",
}
USER = "ha-abcdefghij"
KEY = "the old key"
PIN = VECTORS["pin"]
DOOR = Door(8443, PIN)
WHO = VECTORS["mower_id"], VECTORS["user"], VECTORS["nonce"]


def _proof(key: str, text: str) -> str:
    digest = doors._digest(key, base64.urlsafe_b64decode(VECTORS["salt"]))
    return doors.b64(hmac.new(digest, f"mowbite-auth-1 {text}".encode(), hashlib.sha256).digest())


def _answer(**changes: Any) -> dict[str, Any]:
    return {
        "salt": VECTORS["salt"],
        "rounds": 1,
        "proof": _proof(VECTORS["key"], "mower {} {} {}".format(*WHO)),
        "tls": {"port": 8443, "pin": PIN},
        "tls_proof": VECTORS["tls_proof"],
        "now": 1,
        **changes,
    }


def test_vouched() -> None:
    assert doors.vouched(_answer(), [VECTORS["key"]], *WHO) == DOOR
    # either key will do while there are two
    assert doors.vouched(_answer(), ["new", VECTORS["key"]], *WHO) == DOOR
    # it says it has none, and a mower from before the door
    assert doors.vouched(_answer(tls=None, tls_proof=VECTORS["tls_proof_none"]), [VECTORS["key"]], *WHO) is None
    assert doors.vouched(_answer(tls=None, tls_proof=None), [VECTORS["key"]], *WHO) is None


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        _answer(proof=None),
        _answer(proof="ä"),
        _answer(salt="?"),
        _answer(rounds=10_000_000),
        _answer(proof=_proof("another key", "mower {} {} {}".format(*WHO))),
        # another door than the one it vouches for, one it doesn't vouch for, and "none" from someone in between
        _answer(tls={"port": 8443, "pin": "A" * 43}),
        _answer(tls={"port": 8444, "pin": PIN}),
        _answer(tls={"port": True, "pin": PIN}),
        _answer(tls="none"),
        _answer(tls_proof=None),
        _answer(tls=None),
    ],
)
def test_not_vouched(answer: Any) -> None:
    with pytest.raises(NotTheMower):
        doors.vouched(answer, [VECTORS["key"]], *WHO)


def test_not_for_another_question() -> None:
    for who in (("m-other", *WHO[1:]), (WHO[0], USER, WHO[2]), (*WHO[:2], doors.new_nonce())):
        with pytest.raises(NotTheMower):
            doors.vouched(_answer(), [VECTORS["key"]], *who)
    with pytest.raises(NotTheMower):
        doors.vouched(_answer(), [], *WHO)


def test_key_hash() -> None:
    line = doors.key_hash(KEY)
    _, kind, rounds, salt, made = line.split("$")
    assert (kind, rounds, len(base64.b64decode(salt))) == ("7", "1", 12)
    assert base64.b64decode(made) == hashlib.pbkdf2_hmac("sha512", KEY.encode(), base64.b64decode(salt), 1)
    # the line MowBite OS takes
    assert re.fullmatch(r"\$7\$1\$[A-Za-z0-9+/]{16}\$[A-Za-z0-9+/]{86}==", line)
    assert doors.key_hash(KEY) != line and len(doors.new_key()) == 43 != doors.new_key()


@pytest.fixture(scope="module")
def certified(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, str]:
    """A door with an expired certificate: only its key counts."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MowBite")])
    begin = datetime.datetime(2020, 1, 1)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(begin)
        .not_valid_after(begin + datetime.timedelta(1))
        .sign(key, hashes.SHA256())
    )
    path: Path = tmp_path_factory.mktemp("door") / "door.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    pin = doors.pin_of(made.public_bytes(serialization.Encoding.DER))
    assert pin is not None
    return context, pin


@pytest.mark.parametrize("right", [True, False])
def test_the_key_is_checked_on_a_socket(certified: tuple[ssl.SSLContext, str], right: bool) -> None:
    """The way paho connects: nothing is sent to a wrong key."""
    server, pin = certified
    here, there = socket.socketpair()
    got: list[bytes] = []

    def serve() -> None:
        try:
            with server.wrap_socket(there, server_side=True) as connection:
                got.append(connection.recv(100))
        except OSError:
            got.append(b"")

    thread = threading.Thread(target=serve)
    thread.start()
    context = doors.pinned(pin if right else PIN)
    connection = context.wrap_socket(here, server_hostname="mower", do_handshake_on_connect=False)
    try:
        if right:
            connection.do_handshake()
            connection.sendall(b"login")
        else:
            with pytest.raises(WrongKey):
                connection.do_handshake()
    finally:
        connection.close()
        thread.join(5)
    assert got == [b"login" if right else b""] and context.wrong_key is not right


@pytest.mark.parametrize("right", [True, False])
def test_the_key_is_checked_without_a_socket(certified: tuple[ssl.SSLContext, str], right: bool) -> None:
    """The way aiohttp connects."""
    server_context, pin = certified
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    context = doors.pinned(pin if right else PIN)
    client = context.wrap_bio(to_client, to_server, server_hostname="mower")
    server = server_context.wrap_bio(to_server, to_client, server_side=True)

    def shake() -> None:
        for _ in range(5):
            for side in (client, server):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    continue

    if right:
        shake()
        assert client.version() is not None
    else:
        with pytest.raises(WrongKey):
            shake()


def test_no_old_encryption() -> None:
    assert doors.pinned(PIN).minimum_version is ssl.TLSVersion.TLSv1_2


def test_what_is_no_certificate() -> None:
    assert doors.pin_of(None) is None and doors.pin_of(b"nonsense") is None


def _checked(port: int, context: doors.PinnedContext | None, keepalive: int) -> None:
    """The door only with the check of its key, and no step of it as long as paho would wait."""
    assert (context is not None) is (port == DOOR.port)
    if context is not None:
        assert context.pin == PIN and keepalive <= 30


class Host:
    """What MowBite OS answers on its login topics, with or without the door."""

    def __init__(self, **answer: Any) -> None:
        self.answer = answer
        self.asked: list[tuple[int, Any, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.status: dict[str, Any] = {"schema": 1, "mower_id": WHO[0], "state": "set"}

    def __call__(
        self, host, port, username, password, timeout, identifier=None, context=None, keepalive=60
    ) -> MagicMock:
        self.asked.append((port, username, password))
        _checked(port, context, keepalive)
        told: asyncio.Queue[SimpleNamespace] = asyncio.Queue()

        def tell(topic: str, data: Any) -> None:
            told.put_nowait(SimpleNamespace(topic=topic, payload=json.dumps(data).encode(), retain=False))

        async def subscribe(topic: str) -> None:
            if topic == "mowbite/auth/status":
                tell(topic, self.status)

        async def publish(topic: str, payload: str) -> None:
            call = json.loads(payload)
            assert call["client"] == identifier
            self.calls.append((topic, call))
            tell(f"mowbite/auth/response/{identifier}", {"id": call["id"], **self.answer})

        async def messages() -> AsyncIterator[SimpleNamespace]:
            while True:
                yield await told.get()

        connection = MagicMock()
        connection.__aexit__.return_value = False
        connection.__aenter__.return_value = SimpleNamespace(
            subscribe=subscribe, publish=publish, messages=messages()
        )
        return connection


async def test_find_door() -> None:
    host = Host(result=_answer())
    with (
        patch.object(mower_module, "_client", host),
        patch.object(doors, "new_nonce", return_value=VECTORS["nonce"]),
    ):
        assert await async_find_door("mower", 1883, VECTORS["user"], [VECTORS["key"]], "") == DOOR
        with pytest.raises(NotTheMower):
            await async_find_door("mower", 1883, VECTORS["user"], ["wrong"], "")
        # a host from before the door doesn't know the question, or takes it from no Home Assistant
        for code in (-32601, -32602):
            host.answer = {"error": {"code": code, "message": "no"}}
            assert await async_find_door("mower", 1883, VECTORS["user"], [VECTORS["key"]], "") is None
        host.answer = {"error": {"code": -32603, "message": "broken"}}
        with pytest.raises(CannotConnect):
            await async_find_door("mower", 1883, VECTORS["user"], [VECTORS["key"]], "")
    # asked without a login
    assert {asked for asked in host.asked} == {(1883, None, None)}
    assert host.calls[0][0] == "mowbite/auth/request"
    assert VECTORS["key"] not in json.dumps(host.calls)


async def test_find_door_without_an_answer() -> None:
    host = Host(result=_answer())
    host.status = {"schema": 1}
    with (
        patch.object(mower_module, "_client", host),
        patch.object(mower_module, "HOST_ANSWER", 0.02),
        pytest.raises(CannotConnect),
    ):
        await async_find_door("mower", 1883, USER, [KEY], "")
    assert not host.calls


async def test_renew_key_call() -> None:
    host = Host(result={"now": 1})
    with patch.object(mower_module, "_client", host):
        await mower_module.async_renew_key("mower", DOOR, USER, KEY, "new", "")
        host.answer = {"error": {"code": -32603, "message": "disk full"}}
        with pytest.raises(RpcError):
            await mower_module.async_renew_key("mower", DOOR, USER, KEY, "new", "")
    topic, call = host.calls[0]
    assert (topic, call["method"]) == (f"mowbite/tls/auth/session/{USER}", "auth.rekey")
    # only over the door, and only the hash
    assert host.asked == [(8443, USER, KEY)] * 2 and call["params"]["key_hash"].startswith("$7$1$")


async def test_enter() -> None:
    link = Link(KEY)
    with patch.object(mower_module, "_client", link):
        await mower_module.async_enter("mower", DOOR, USER, KEY)
        with pytest.raises(InvalidAuth):
            await mower_module.async_enter("mower", DOOR, USER, "wrong")
        link.door_open = False
        with pytest.raises(CannotConnect):
            await mower_module.async_enter("mower", DOOR, USER, KEY)
        link.wrong_key = True
        with pytest.raises(WrongKey):
            await mower_module.async_enter("mower", DOOR, USER, KEY)
        with pytest.raises(WrongKey):
            await mower_module.async_probe("mower", 1883, USER, KEY, "", door=DOOR)
        link.door_open, link.wrong_key = True, False
        await mower_module.async_probe("mower", 1883, USER, KEY, "", door=DOOR)
    assert {port for port, _ in link.tried} == {8443}


class Link:
    """The broker as the mower's connection sees it: which key it takes where, until it drops the connection."""

    def __init__(self, *takes: str, door_open: bool = True, wrong_key: bool = False) -> None:
        self.takes = set(takes)
        self.door_open, self.wrong_key = door_open, wrong_key
        self.tried: list[tuple[int, Any]] = []
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.actions: list[str] = []
        self.state = {**ROBOT_STATE, "current_state": "IDLE", "current_sub_state": ""}

    def __call__(
        self, host, port, username, password, timeout, identifier=None, context=None, keepalive=60
    ) -> MagicMock:
        self.tried.append((port, password))
        _checked(port, context, keepalive)

        async def messages() -> AsyncIterator[SimpleNamespace]:
            status = {"schema": 1, "state": "set", "tls": {"port": 8443, "pin": PIN}}
            for topic, data in (("mowbite/auth/status", status), ("robot_state/json", self.state)):
                yield SimpleNamespace(topic=topic, payload=json.dumps(data).encode(), retain=True)
            await asyncio.Event().wait()

        async def publish(topic: str, payload: str) -> None:
            if topic == "action":
                self.actions.append(payload)
            else:
                self.sent.append((topic, json.loads(payload)))

        connection = MagicMock()
        connection.__aexit__.return_value = False
        if context is not None and self.wrong_key:
            context.wrong_key = True
            connection.__aenter__.side_effect = aiomqtt.MqttError("the key isn't the mower's")
        elif context is not None and not self.door_open:
            connection.__aenter__.side_effect = aiomqtt.MqttError("refused")
        elif username is not None and password not in self.takes:
            connection.__aenter__.side_effect = aiomqtt.MqttCodeError(135)
        else:
            connection.__aenter__.return_value = SimpleNamespace(
                subscribe=AsyncMock(), publish=publish, messages=messages()
            )
        return connection


@pytest.fixture
def quick() -> Iterator[None]:
    with (
        patch.object(mower_module, "RECONNECT_MIN", 0),
        patch.object(mower_module, "RECONNECT_SOON", 0),
        patch.object(mower_module, "REKEY_DROP", 0),
    ):
        yield


async def _until(done: Any) -> None:
    async with asyncio.timeout(5):
        while not done():
            await asyncio.sleep(0)


async def _end(mower: Mower, task: asyncio.Task[None]) -> None:
    mower.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_moves_and_renews(quick: None) -> None:
    link = Link(KEY)
    mower = Mower("mower", 1883, USER, KEY, "")
    order: list[Any] = []

    async def keep(key: str) -> bool:
        order.append(("kept", key))
        return True

    async def renew(host, door, username, password, key, prefix) -> None:
        order.append(("sent", key))
        assert (door, password) == (DOOR, KEY)
        link.takes = {key}

    mower.keep_key = keep

    def access() -> None:
        now = mower.password, mower.door, mower.renewed
        if mower.door is not None and now not in order:
            order.append(now)

    mower.add_listener("access", access)
    with (
        patch.object(mower_module, "_client", link),
        patch.object(mower_module, "async_find_door", AsyncMock(return_value=DOOR)),
        patch.object(mower_module, "async_renew_key", renew),
    ):
        # not while it mows
        link.state["current_state"] = "MOWING"
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.available)
        mower.check()
        assert mower._tending is None and mower.door is None
        mower.state = {**ROBOT_STATE, "current_state": "IDLE", "current_sub_state": ""}
        link.state = mower.state
        mower.check()
        await _until(lambda: mower.door == DOOR and mower.connected)
        # up again, now over it
        await _until(lambda: len(link.sent) == 2 and mower.available)
        assert link.sent[-1][0] == f"mowbite/tls/auth/session/{USER}"
        assert (link.sent[-1][1]["method"], link.sent[-1][1]["params"]) == ("auth.link", {"kind": "pinned"})
        mower.check()
        await _until(lambda: mower.renewed and mower.connected)
        await _end(mower, task)
    new = mower.password
    # stored before the mower got it, and only used for good once it was let in with it
    assert order == [(KEY, DOOR, False), ("kept", new), ("sent", new), (new, DOOR, True)]
    # nothing went to the open port after the move
    ports = [port for port, _ in link.tried]
    assert ports == [1883] + [8443] * (len(ports) - 1)
    assert not mower.login_needed


async def test_back_right_away_after_leaving() -> None:
    link = Link(KEY)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, True)
    with patch.object(mower_module, "_client", link), patch.object(mower_module, "RECONNECT_SOON", 0):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.available)
        mower._leave()
        async with asyncio.timeout(1):
            await _until(lambda: len(link.tried) == 2 and mower.connected)
        await _end(mower, task)


async def test_set_off_while_it_moves() -> None:
    mower = Mower("mower", 1883, USER, KEY, "")
    mower._connected = True
    mower.handle("robot_state/json", json.dumps({**ROBOT_STATE, "current_state": "IDLE"}).encode())
    mower.handle("mowbite/auth/status", json.dumps({"state": "set", "tls": {"port": 8443, "pin": PIN}}).encode())

    async def enter(*args: Any) -> None:
        mower.handle("robot_state/json", json.dumps({**ROBOT_STATE, "current_state": "MOWING"}).encode())

    with (
        patch.object(mower_module, "async_find_door", AsyncMock(return_value=DOOR)),
        patch.object(mower_module, "async_enter", enter),
    ):
        mower.check()
        assert mower._tending is not None
        await mower._tending
    assert mower.door is None and not mower.door_unused


async def test_let_in_before_the_answer(quick: None) -> None:
    """The mower took the new key and dropped the connection, only the answer never came."""
    link = Link(KEY)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower.keep_key = AsyncMock(return_value=True)
    connected: list[bool] = []

    async def renew(host, door, username, password, key, prefix) -> None:
        link.takes = {key}
        mower._use_next = True
        mower._leave()
        await _until(lambda: mower.renewed and mower.connected and mower.available)
        raise CannotConnect

    with patch.object(mower_module, "_client", link), patch.object(mower_module, "async_renew_key", renew):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.available)
        mower.check()
        assert mower._tending is not None
        await mower._tending
        new = mower.password
        mower._leave()
        await _until(lambda: not mower.connected)
        await _until(lambda: mower.connected)
        connected.append(mower.connected)
        await _end(mower, task)
    assert link.tried[-1] == (8443, new) and new != KEY and connected and not mower.login_needed


async def test_the_gap_waits_and_keeps_a_pause(quick: None) -> None:
    """The mower sets off before the connection is dropped for the new key: that waits. A pause pressed while it's
    away goes out once it's back."""
    link = Link(KEY)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower.keep_key = AsyncMock(return_value=True)
    mowing = json.dumps({**ROBOT_STATE, "current_state": "MOWING"}).encode()

    async def renew(*args: Any) -> None:
        mower.handle("robot_state/json", mowing)
        raise CannotConnect

    with patch.object(mower_module, "_client", link), patch.object(mower_module, "async_renew_key", renew):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.available)
        connection = mower._client
        mower.check()
        for _ in range(50):
            await asyncio.sleep(0)
        assert mower._client is connection
        mower._tending.cancel()
        link.state["current_state"] = "MOWING"

        gone: list[bool] = []
        mower.add_listener("state", lambda: gone.append(mower.available))
        mower._leave()
        await _until(lambda: not mower.connected)
        # it's no unavailable entity Home Assistant would drop the pause for
        assert mower.available and gone and all(gone)
        # the entities and the card ask this first. what sets it moving isn't kept for later
        assert mower.refusal(mower_module.ACTION_PAUSE) is None
        assert mower.refusal(mower_module.ACTION_START) == "not_connected"
        with patch.object(mower_module, "STOP_ANSWER", 0.2), pytest.raises(mower_module.NotStopped):
            await mower.async_stop(mower_module.ACTION_PAUSE)
        assert (mower.connected, link.actions) == (True, [mower_module.ACTION_PAUSE])
        await _end(mower, task)


async def test_a_pause_isnt_kept_for_long() -> None:
    """The connection doesn't come back: whoever paused hears it, nothing stops the mower much later."""
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower.handle("robot_state/json", json.dumps({**ROBOT_STATE, "current_state": "MOWING"}).encode())
    with patch.object(mower_module, "BACK_WITHIN", 0.05), patch.object(mower_module, "STOP_REPEAT", 0.02):
        mower._leaving = MagicMock()
        mower._leave()
        assert mower.available
        # pressed twice it's no other
        first = asyncio.create_task(mower.async_stop(mower_module.ACTION_PAUSE))
        await asyncio.sleep(0)
        with pytest.raises(CannotConnect):
            await mower.async_stop(mower_module.ACTION_PAUSE)
        with pytest.raises(CannotConnect):
            await first
        assert not mower.available and mower.refusal(mower_module.ACTION_PAUSE) == "not_connected"
        await _until(lambda: mower._stopping is None)


async def test_a_stripped_answer_is_no_success() -> None:
    mower = Mower("mower", 1883, USER, KEY, "")
    mower.door_offered = True
    with patch.object(mower_module, "async_find_door", AsyncMock(return_value=None)):
        await mower._move_to_door()
        await mower._move_to_door()
    assert mower.door is None and mower.door_unused


@pytest.mark.parametrize("busy", ["_stopping", "_emergency_stops", "_rpc", "state", "off", None])
async def test_only_while_nothing_waits(busy: str | None) -> None:
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower._connected = busy != "off"
    mower.handle(
        "robot_state/json",
        json.dumps({**ROBOT_STATE, "current_state": "DOCKING" if busy == "state" else "IDLE"}).encode(),
    )
    waiting = MagicMock()
    if busy == "_stopping":
        mower._stopping = waiting
    elif busy == "_emergency_stops":
        mower._emergency_stops.add(waiting)
    elif busy == "_rpc":
        mower._rpc["1"] = waiting
    mower.keep_key = AsyncMock(return_value=True)
    with (
        patch.object(mower_module, "async_renew_key", AsyncMock(side_effect=RpcError("no"))) as renew,
        patch.object(mower_module, "REKEY_DROP", 0),
    ):
        mower.check()
        if mower._tending is not None:
            await mower._tending
        assert renew.await_count == (busy is None)
        # turned down, it isn't used, and not sent again right away
        assert not mower._use_next
        mower.check()
        if mower._tending is not None:
            await mower._tending
        assert renew.await_count == (busy is None)
        # the mower set off while the key was being stored
        if busy is not None:
            await mower._renew_key(DOOR)
            renew.assert_not_awaited()


async def test_cancelled_while_it_connects() -> None:
    """It connects all the same, in a thread, and would stay open with nobody to close it."""
    there = asyncio.Event()
    connection = MagicMock()
    connection.__aenter__.side_effect = there.wait
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01), mower_module._Connection(connection):
            pass
    connection.__aexit__.assert_not_called()
    there.set()
    await _until(lambda: not mower_module._Connection._late)
    connection.__aexit__.assert_awaited_once_with(None, None, None)
    # one that fails late says nothing to anyone
    connection.__aenter__.side_effect = aiomqtt.MqttError("off")
    with pytest.raises(aiomqtt.MqttError):
        async with mower_module._Connection(connection):
            pass


async def test_only_accounts_of_the_mower() -> None:
    mower = Mower("mower", 1883, "homeassistant", KEY, "")
    mower._connected = True
    mower.handle("robot_state/json", json.dumps({**ROBOT_STATE, "current_state": "IDLE"}).encode())
    mower.handle("mowbite/auth/status", json.dumps({"state": "set", "tls": {"port": 8443, "pin": PIN}}).encode())
    mower.check()
    assert mower.door_offered and mower._tending is None


async def test_ends_with_the_entry() -> None:
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower._connected = True
    mower.handle("robot_state/json", json.dumps({**ROBOT_STATE, "current_state": "IDLE"}).encode())
    mower.keep_key = lambda key: asyncio.Event().wait()  # type: ignore[assignment,return-value]
    mower.check()
    await asyncio.sleep(0)
    mower.close()
    assert mower._tending is not None
    with pytest.raises(asyncio.CancelledError):
        await mower._tending


@pytest.mark.parametrize("has_new", [True, False])
async def test_either_key(quick: None, has_new: bool) -> None:
    """No answer about the new key: the mower has it or not, both are tried and no login is asked for."""
    link = Link("new" if has_new else KEY)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, False, "new")
    asked: list[bool] = []
    mower.add_listener("login", lambda: asked.append(mower.login_needed))
    with patch.object(mower_module, "_client", link):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.connected)
        await _end(mower, task)
    assert mower.renewed is has_new and mower.password == ("new" if has_new else KEY)
    assert True not in asked and link.tried[0] == (8443, "new")
    # the same one is sent again
    assert mower._next_key == (None if has_new else "new")


async def test_neither_key(quick: None) -> None:
    link = Link("another")
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, False, "new")
    with patch.object(mower_module, "_client", link):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.login_needed)
        await _end(mower, task)
    assert link.tried[:6] == [(8443, "new"), (8443, KEY)] * 3


async def test_off_between_the_two_keys(quick: None) -> None:
    """The mower gone after it turned one key down: it's waited for as always, not asked over and over."""
    link = Link("another")
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, False, "new")
    link.door_open = True
    waits: list[float] = []
    sleep = asyncio.sleep

    async def wait(delay: float) -> None:
        link.door_open = False
        waits.append(delay)
        await sleep(0)

    with (
        patch.object(mower_module, "_client", link),
        patch.object(mower_module, "async_find_door", AsyncMock(side_effect=RuntimeError("broken"))),
        patch.object(mower_module, "RECONNECT_MIN", 5),
        patch.object(mower_module, "RECONNECT_SOON", 1),
        patch.object(mower_module.asyncio, "sleep", wait),
    ):
        task = asyncio.create_task(mower.run())
        async with asyncio.timeout(5):
            while len(waits) < 5:
                await sleep(0)
        await _end(mower, task)
    assert waits[:5] == [1, 5, 10, 20, 40]


async def test_the_key_changes_while_it_connects(quick: None) -> None:
    """Let in with the old key while the next one is just being sent: that says nothing about the next one. And a
    connection still being made without the door when the door is found doesn't end it all."""
    link = Link(KEY)
    mower = Mower("mower", 1883, USER, KEY, "")
    tries: list[int] = []

    def client(*args: Any, **kwargs: Any) -> MagicMock:
        connection = link(*args, **kwargs)
        tries.append(args[1])
        if len(tries) == 1:

            async def off() -> None:
                mower.door, mower._next_key, mower._use_next = DOOR, "new", True
                raise aiomqtt.MqttError("off")

            connection.__aenter__.side_effect = off
        return connection

    with patch.object(mower_module, "_client", client):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.connected)
        await _end(mower, task)
    assert tries == [1883, 8443, 8443] and mower.password == KEY and mower._next_key == "new"


async def test_a_key_that_cant_be_stored_isnt_sent() -> None:
    mower = Mower("mower", 1883, USER, KEY, "", DOOR)
    mower.keep_key = AsyncMock(return_value=False)
    with patch.object(mower_module, "async_renew_key", AsyncMock()) as renew:
        await mower._renew_key(DOOR)
    renew.assert_not_awaited()
    assert mower.password == KEY and mower._next_key is None


async def test_another_key_behind_the_door(quick: None) -> None:
    link = Link(KEY, wrong_key=True)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, True)
    with patch.object(mower_module, "_client", link):
        task = asyncio.create_task(mower.run())
        await _until(lambda: mower.door_trouble == DOOR_KEY)
        assert mower.login_needed
        link.wrong_key = False
        await _until(lambda: mower.connected)
        assert not mower.login_needed
        await _end(mower, task)
    assert {port for port, _ in link.tried} == {8443}


@pytest.mark.parametrize(
    ("says", "gone"), [(None, True), (DOOR, False), (CannotConnect(), False), (NotTheMower(), False)]
)
async def test_door_shut(quick: None, says: Any, gone: bool) -> None:
    link = Link(KEY, door_open=False)
    mower = Mower("mower", 1883, USER, KEY, "", DOOR, True)
    find = AsyncMock(side_effect=says if isinstance(says, Exception) else None, return_value=says)
    with (
        patch.object(mower_module, "_client", link),
        patch.object(mower_module, "async_find_door", find),
        patch.object(mower_module, "DOOR_GONE_AFTER", 0.05),
    ):
        task = asyncio.create_task(mower.run())
        await _until(lambda: find.await_count > 1)
        # a mower that's just starting has none for a moment
        assert not mower.login_needed
        await asyncio.sleep(0.1)
        await _until(lambda: find.await_count > 5)
        assert mower.door_trouble == (DOOR_GONE if gone else None) and mower.login_needed is gone
        await _end(mower, task)
    # never back to the open port with the login
    assert {port for port, _ in link.tried} == {8443}


@pytest.mark.parametrize("other_hangs", [True, False])
@pytest.mark.parametrize("answers", ["open", "door", None])
async def test_emergency_stop_never_with_the_login(answers: str | None, other_hangs: bool) -> None:
    """Without encryption and over the door at once, whatever is wrong with either."""
    tried: list[tuple[int, Any, Any]] = []
    names: dict[int, set[str | None]] = {1883: set(), 8443: set()}

    def client(
        host, port, username, password, timeout, identifier=None, context=None, keepalive=60
    ) -> MagicMock:
        tried.append((port, username, password))
        names[port].add(identifier)
        _checked(port, context, keepalive)
        # paho waits that long for each step, longer than the stop has
        assert context is None or keepalive == mower_module.STOP_CONNECT

        async def messages() -> AsyncIterator[SimpleNamespace]:
            yield SimpleNamespace(topic="x", payload=b'{"stopped": true}', retain=False)

        connection = MagicMock()
        connection.__aexit__.return_value = False
        if port == {"open": 1883, "door": 8443, None: 0}[answers]:
            connection.__aenter__.return_value = SimpleNamespace(
                subscribe=AsyncMock(), publish=AsyncMock(), messages=messages()
            )
        elif other_hangs:
            connection.__aenter__.side_effect = partial(asyncio.sleep, 1.2)
        else:
            connection.__aenter__.side_effect = aiomqtt.MqttCodeError(135)
        return connection

    mower = Mower("mower", 1883, USER, KEY, "", DOOR, True)
    with (
        patch.object(mower_module, "_client", client),
        patch.object(mower_module, "STOP_CONFIRM", 1),
        patch.object(mower_module, "STOP_RETRY", 0.01),
    ):
        if answers is None:
            with pytest.raises(NotConfirmed):
                await mower.async_emergency_stop()
            assert {port for port, _, _ in tried} == {1883, 8443}
        else:
            async with asyncio.timeout(0.8):
                await mower.async_emergency_stop()
            # the other way ends with it
            for _ in range(5):
                await asyncio.sleep(0)
            assert not mower._stop_ways
        await _until(lambda: not mower._stop_ways and not mower_module._Connection._late)
    # a client id on both ways would have the broker drop one of them
    assert len(names[1883]) == len(names[8443]) == 1 and names[1883] != names[8443]
    assert {login for _, *login in map(list, tried) for login in login} == {None}


def test_camera_address() -> None:
    assert mowers_address("https://192.168.1.5:8443/camera/mjpeg/x", True)
    assert mowers_address("http://192.168.1.5:8083/x") and mowers_address("http://192.168.1.5:8083/x", True) is None


# in Home Assistant

WHERE = {CONF_HOST: "mower", CONF_PORT: 1883, CONF_PREFIX: ""}
LOGIN = {CONF_USERNAME: USER, CONF_PASSWORD: KEY}
KEPT = {"port": 8443, "pin": PIN, "renewed": True}


def _entry(hass: HomeAssistant, **data: Any) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Tron", unique_id="mower:1883/", data={**WHERE, **LOGIN, **data})
    entry.add_to_hass(hass)
    return entry


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> Mower:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data.mower


async def test_entry_keeps_the_door_and_the_key(hass: HomeAssistant, no_connection: None) -> None:
    entry = _entry(hass)
    mower = await _set_up(hass, entry)
    assert mower.door is None and mower.keep_key is not None
    # nothing to store it with yet
    assert not await mower.keep_key("new")
    mower.door = DOOR
    mower.notify("access")
    assert entry.data[CONF_DOOR] == {**KEPT, "renewed": False} and entry.data[CONF_PASSWORD] == KEY
    assert await mower.keep_key("new")

    # restarted before the mower answered: both keys are known, also when the entry itself wasn't written anymore
    for data in (dict(entry.data), {**WHERE, **LOGIN}):
        hass.config_entries.async_update_entry(entry, data=data)
        await hass.config_entries.async_reload(entry.entry_id)
        mower = entry.runtime_data.mower
        assert (mower.door, mower.renewed, mower._keys) == (DOOR, False, ["new", KEY])

    mower._let_in(KEY)
    assert entry.data[CONF_PASSWORD] == KEY and mower._keys == ["new", KEY]
    mower._let_in("new")
    assert entry.data[CONF_PASSWORD] == "new" and entry.data[CONF_DOOR] == KEPT
    await hass.config_entries.async_reload(entry.entry_id)
    mower = entry.runtime_data.mower
    assert (mower.door, mower.renewed, mower._keys) == (DOOR, True, ["new"])

    diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, entry), default=str)
    assert PIN not in diagnostics and USER not in diagnostics and '"encrypted": true' in diagnostics

    # another login has nothing of it, and the mower of before doesn't put the old one back
    hass.config_entries.async_update_entry(entry, data={**WHERE, CONF_USERNAME: "ha-0123456789", CONF_PASSWORD: "x"})
    mower.notify("access")
    assert entry.data[CONF_PASSWORD] == "x" and CONF_DOOR not in entry.data
    await hass.config_entries.async_reload(entry.entry_id)
    mower = entry.runtime_data.mower
    assert (mower.door, mower._keys) == (None, ["x"])
    await hass.config_entries.async_remove(entry.entry_id)
    assert await _next_key_store(hass, entry.entry_id).async_load() is None


async def test_a_renewed_key_has_no_other(hass: HomeAssistant, no_connection: None) -> None:
    entry = _entry(hass, **{CONF_DOOR: KEPT})
    stored = {"username": USER, "key": "left over", "port": 8443, "pin": PIN}
    await _next_key_store(hass, entry.entry_id).async_save(stored)
    assert (await _set_up(hass, entry))._keys == [KEY]


def test_the_key_is_written_through() -> None:
    """To the disk before the mower gets it, readable by Home Assistant only."""
    with patch("custom_components.mowbite.Store") as store:
        _next_key_store(MagicMock(), "1")
    assert store.call_args.kwargs == {"private": True, "atomic_writes": True}


async def test_a_store_that_fails(hass: HomeAssistant, no_connection: None) -> None:
    mower = await _set_up(hass, _entry(hass, **{CONF_DOOR: KEPT}))
    with patch("homeassistant.helpers.storage.Store.async_save", AsyncMock()):
        assert mower.keep_key is not None and not await mower.keep_key("new")


async def test_says_when_the_door_is_shut(hass: HomeAssistant, no_connection: None) -> None:
    entry = _entry(hass, **{CONF_DOOR: KEPT})
    mower = await _set_up(hass, entry)
    issue = (DOMAIN, f"door_shut_{entry.entry_id}")
    find = AsyncMock(return_value=DOOR)
    with patch.object(mower_module, "async_find_door", find):
        await mower._look_for_door(False)
        assert ir.async_get(hass).async_get_issue(*issue) is None
        with patch.object(mower_module, "DOOR_SHUT_AFTER", 0):
            await mower._look_for_door(False)
            assert ir.async_get(hass).async_get_issue(*issue) is not None and not mower.login_needed
            # the door is on another port, with the same key
            find.return_value = Door(9443, PIN)
            await mower._look_for_door(False)
            assert mower.door == Door(9443, PIN) and entry.data[CONF_DOOR]["port"] == 9443
            # with another one it isn't, whoever vouches for it
            find.return_value = Door(9443, "A" * 43)
            await mower._look_for_door(False)
            assert mower.door == Door(9443, PIN) and entry.data[CONF_DOOR]["pin"] == PIN
            # off, without a door, and in again: nothing to tell anymore
            for says, wrong_key in ((CannotConnect(), False), (None, False), (None, True)):
                find.side_effect, find.return_value = None, DOOR
                await mower._look_for_door(False)
                assert ir.async_get(hass).async_get_issue(*issue) is not None
                find.side_effect, find.return_value = says, None
                await mower._look_for_door(wrong_key)
                assert ir.async_get(hass).async_get_issue(*issue) is None
            find.side_effect, find.return_value = None, DOOR
            await mower._look_for_door(False)
            mower._let_in(KEY)
            mower.notify("door")
            assert ir.async_get(hass).async_get_issue(*issue) is None


async def test_says_when_it_isnt_encrypted(hass: HomeAssistant, no_connection: None) -> None:
    entry = _entry(hass)
    mower = await _set_up(hass, entry)
    issue = (DOMAIN, f"not_encrypted_{entry.entry_id}")
    mower.handle("mowbite/auth/status", json.dumps({"state": "set", "tls": {"port": 8443, "pin": PIN}}).encode())
    with patch.object(mower_module, "async_find_door", AsyncMock(return_value=DOOR)):
        for tries, told in ((1, False), (2, True)):
            with patch.object(mower_module, "async_enter", AsyncMock(side_effect=CannotConnect)):
                await mower._move_to_door()
            assert (mower._door_failed, ir.async_get(hass).async_get_issue(*issue) is not None) == (tries, told)
    # without one it's nothing to tell
    mower.handle("mowbite/auth/status", json.dumps({"state": "set", "tls": None}).encode())
    assert ir.async_get(hass).async_get_issue(*issue) is None


@pytest.mark.parametrize(
    ("trouble", "step"), [(DOOR_KEY, "reauth_new_key"), (DOOR_GONE, "reauth_not_encrypted")]
)
async def test_asks_for_a_new_access(hass: HomeAssistant, no_connection: None, trouble: str, step: str) -> None:
    entry = _entry(hass, **{CONF_DOOR: KEPT})
    mower = await _set_up(hass, entry)
    mower.door_trouble = trouble
    mower.notify("login")
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress()
    assert (flow["context"]["source"], flow["step_id"]) == (SOURCE_REAUTH, step)

    # the login of before goes only over the door, never to the open port
    find = AsyncMock(return_value=None)
    probe = AsyncMock(side_effect=WrongKey if trouble == DOOR_KEY else CannotConnect)
    with (
        patch("custom_components.mowbite.config_flow.async_probe", probe),
        patch("custom_components.mowbite.config_flow.async_find_door", find),
    ):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], LOGIN)
        assert result["step_id"] == step
        assert result["errors"] == {"base": "old_login" if trouble == DOOR_KEY else "not_encrypted"}
        probe.assert_awaited_once_with("mower", 1883, USER, KEY, "", door=DOOR)
        find.assert_not_awaited()

        # a new one doesn't go out unencrypted either while the mower has a door, or doesn't say
        new = {CONF_USERNAME: "ha-0123456789", CONF_PASSWORD: "new"}
        probe.side_effect = CannotConnect
        for finds, error in ((DOOR, "not_encrypted"), (CannotConnect(), "cannot_connect")):
            find.side_effect, find.return_value = finds if isinstance(finds, Exception) else None, finds
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], new)
            assert result["errors"] == {"base": error}
        # nor does one with a mistyped name
        wrong = {CONF_USERNAME: "ha-012345678", CONF_PASSWORD: "new"}
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], wrong)
        assert result["errors"] == {"base": "no_access"}
        assert all(call.kwargs == {"door": DOOR} for call in probe.await_args_list)

        # it has none anymore: that has to be known before a new one goes out. copied with a space it's the same
        find.side_effect, find.return_value = None, None
        probe.side_effect = None
        count = probe.await_count
        spaced = {CONF_USERNAME: " HA-0123456789 ", CONF_PASSWORD: "new "}
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], spaced)
        if trouble == DOOR_KEY:
            assert result["errors"] == {"base": "no_door"} and probe.await_count == count
            result = await hass.config_entries.flow.async_configure(flow["flow_id"], new)
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful" and entry.data == {**WHERE, **new}
    probe.assert_awaited_with("mower", 1883, "ha-0123456789", "new", "")


async def test_asks_nothing_anymore_once_its_back(hass: HomeAssistant, no_connection: None) -> None:
    mower = await _set_up(hass, _entry(hass, **{CONF_DOOR: KEPT}))
    mower.door_trouble = DOOR_KEY
    mower.notify("login")
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress()
    # it's off now, that answers nothing
    mower.door_trouble = None
    mower.notify("login")
    assert hass.config_entries.flow.async_progress()
    mower._connected = True
    mower.notify("login")
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()


@pytest.mark.parametrize(
    ("find", "probe", "error", "door"),
    [
        (DOOR, [None], None, {**KEPT, "renewed": False}),
        # shut for Home Assistant: as before, the entry tries again
        (DOOR, [CannotConnect, None], None, None),
        (None, [None], None, None),
        (CannotConnect, [None], None, None),
        # a wrong password is told without it ever going out
        (NotTheMower, [], "invalid_access", None),
        (DOOR, [InvalidAuth], "invalid_access", None),
        (DOOR, [WrongKey], "wrong_key", None),
    ],
)
async def test_set_up_over_the_door(
    hass: HomeAssistant, find: Any, probe: list[Any], error: str | None, door: dict[str, Any] | None
) -> None:
    finds = AsyncMock(**({"side_effect": find} if isinstance(find, type) else {"return_value": find}))
    probes = AsyncMock(side_effect=probe)
    with (
        patch("custom_components.mowbite.async_setup_entry", AsyncMock(return_value=True)),
        patch("custom_components.mowbite.config_flow.async_find_door", finds),
        patch("custom_components.mowbite.config_flow.async_probe", probes),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {**WHERE, **LOGIN})
        await hass.async_block_till_done()
    if error is not None:
        assert (result["type"], result["errors"]) == (FlowResultType.FORM, {"base": error})
        # not once without the check of the key
        assert all(call.kwargs.get("door") == DOOR for call in probes.await_args_list)
        return
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"].get(CONF_DOOR) == door
    assert probes.await_count == len(probe)


async def test_moved_to_plain_openmower(hass: HomeAssistant) -> None:
    """Another broker with a login of its own, or none: nothing of the door's is asked. A login may be a mistyped
    access, it goes out unencrypted only once the user knows."""
    for name in (None, "homeassistant", "ha-mqtt", "a-0123456789"):
        login = {CONF_USERNAME: name, CONF_PASSWORD: "x"} if name else {}
        entry = _entry(hass, **{CONF_DOOR: KEPT})
        probe = AsyncMock()
        with (
            patch("custom_components.mowbite.async_setup_entry", AsyncMock(return_value=True)),
            patch("custom_components.mowbite.config_flow.async_find_door", AsyncMock(side_effect=AssertionError)),
            patch("custom_components.mowbite.config_flow.async_probe", probe),
        ):
            result = await entry.start_reconfigure_flow(hass)
            moved = {CONF_HOST: "elsewhere", CONF_PORT: 1883, **login}
            if name:
                for password in ("y", "x"):
                    result = await hass.config_entries.flow.async_configure(
                        result["flow_id"], {**moved, CONF_PASSWORD: password}
                    )
                    assert result["errors"] == {"base": "other_login"}
                probe.assert_not_awaited()
            result = await hass.config_entries.flow.async_configure(result["flow_id"], moved)
            await hass.async_block_till_done()
        assert result["reason"] == "reconfigure_successful" and CONF_DOOR not in entry.data
        await hass.config_entries.async_remove(entry.entry_id)


async def test_moved_with_the_same_login(hass: HomeAssistant) -> None:
    """The login that came by the door keeps to it at another address too; one that went out open gets a new key."""
    for kept, expected in ((KEPT, KEPT), (None, {**KEPT, "renewed": False})):
        entry = _entry(hass, **({CONF_DOOR: kept} if kept else {}))
        probe = AsyncMock()
        with (
            patch("custom_components.mowbite.async_setup_entry", AsyncMock(return_value=True)),
            patch("custom_components.mowbite.config_flow.async_find_door", AsyncMock(return_value=DOOR)),
            patch("custom_components.mowbite.config_flow.async_probe", probe),
        ):
            result = await entry.start_reconfigure_flow(hass)
            moved = {CONF_HOST: "elsewhere", CONF_PORT: 1883, **LOGIN}
            result = await hass.config_entries.flow.async_configure(result["flow_id"], moved)
            await hass.async_block_till_done()
        assert result["reason"] == "reconfigure_successful" and entry.data[CONF_DOOR] == expected
        assert [call.kwargs for call in probe.await_args_list] == [{"door": DOOR}]
        await hass.config_entries.async_remove(entry.entry_id)
