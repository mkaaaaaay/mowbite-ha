"""The mower's cameras on MowBite OS."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components.camera import async_get_image
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.mowbite.mower import Mower, RpcError

from .conftest import ROBOT_STATE, send
from .test_planning import PLANNER_ANSWERS, FakeRpc, setup_mower

FRONT = "camera.openmower_front"
REAR = "camera.openmower_rear"
URL = "http://192.168.2.50:8889/mjpeg/front?token=abc"
PICTURE = b"\xff\xd8\xff\xe0 a picture \xff\xd9"
HEADERS = {"Content-Type": "multipart/x-mixed-replace; boundary=frame"}

CAMERAS = [
    {
        "id": "front",
        "name": "Front",
        "kind": "obstacle",
        "position": "front",
        "width": 640,
        "height": 480,
        "detections": True,
        "protocols": ["mjpeg"],
        "available": True,
    },
    {
        "id": "rear",
        "name": "Rear",
        "kind": "rear",
        "position": "rear",
        "width": 640,
        "height": 480,
        "detections": False,
        "protocols": ["webrtc", "mjpeg"],
        "available": False,
        "reason": "NO_SIGNAL",
    },
    {
        "id": "stereo",
        "name": "Stereo",
        "kind": "stereo",
        "position": "front",
        "width": 640,
        "height": 480,
        "detections": False,
        "protocols": ["webrtc"],
        "available": True,
    },
]


def mjpeg(*pictures: bytes) -> bytes:
    """A stream as the mower sends it: each part with its own Content-Length."""
    body = b""
    for picture in pictures:
        body += b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n%s\r\n" % (len(picture), picture)
    return body


def answers(**more: Any) -> dict[str, Any]:
    methods = [*PLANNER_ANSWERS["rpc.methods"], "camera.list", "camera.stream"]
    stream = {"url": URL, "protocol": "mjpeg", "expires": 2000000000, "detections": True}
    return {**PLANNER_ANSWERS, "rpc.methods": methods, "camera.list": CAMERAS, "camera.stream": stream, **more}


def streams(rpc: FakeRpc) -> list[Any]:
    return [params for method, params in rpc.calls if method == "camera.stream"]


async def test_a_camera_for_each_the_mower_has(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    await setup_mower(hass, entry, FakeRpc(answers()))
    front = hass.states.get(FRONT)
    assert front.state == "idle"
    assert front.attributes["friendly_name"] == "OpenMower Front"
    assert front.attributes["position"] == "front"
    assert front.attributes["kind"] == "obstacle"
    # one that can't stream right now
    assert hass.states.get(REAR).state == STATE_UNAVAILABLE
    # one that only gives WebRTC
    assert hass.states.get("camera.openmower_stereo").state == STATE_UNAVAILABLE


async def test_openmower_has_none(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    rpc = FakeRpc(PLANNER_ANSWERS)
    await setup_mower(hass, entry, rpc)
    assert not hass.states.async_entity_ids("camera")
    assert not any(method == "camera.list" for method, _ in rpc.calls)


async def test_still_is_the_streams_first_picture(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, content=mjpeg(PICTURE), headers=HEADERS)
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    image = await async_get_image(hass, FRONT)
    assert image.content == PICTURE
    assert streams(rpc) == [{"id": "front", "protocol": "mjpeg"}]
    # shown again for a few seconds, the mower's places are few
    assert (await async_get_image(hass, FRONT)).content == PICTURE
    assert len(streams(rpc)) == 1
    # one that can't stream isn't asked
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, REAR)
    assert len(streams(rpc)) == 1


async def test_live_picture_passed_on(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client: Any,
) -> None:
    body = mjpeg(PICTURE, PICTURE)
    aioclient_mock.get(URL, content=body, headers=HEADERS)
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    client = await hass_client()
    response = await client.get(f"/api/camera_proxy_stream/{FRONT}")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("multipart/x-mixed-replace")
    # a viewer slower than the stream misses pictures rather than falling behind
    assert await response.read() in (mjpeg(PICTURE), body)
    # the stream ended with the mower's, the next viewer gets a new one
    await client.get(f"/api/camera_proxy_stream/{FRONT}")
    assert len(streams(rpc)) == 2


async def test_one_stream_for_everyone_watching(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, content=mjpeg(PICTURE, PICTURE), headers=HEADERS)
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    feed = hass.data["camera"].get_entity(FRONT)._feed
    one = await feed.watch()
    two = await feed.watch()
    assert len(streams(rpc)) == 1
    for queue in (one, two):
        got = []
        while (picture := await queue.get()) is not None:
            got.append(picture)
        assert got and set(got) == {PICTURE}
    # a still while it runs is its newest picture
    assert (await async_get_image(hass, FRONT)).content == PICTURE
    assert len(streams(rpc)) == 1
    feed.leave(one)
    feed.leave(two)


async def test_only_pictures_are_passed_on(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client: Any,
) -> None:
    aioclient_mock.get(URL, text="<html>something else</html>", headers={"Content-Type": "text/html"})
    await setup_mower(hass, entry, FakeRpc(answers()))
    client = await hass_client()
    assert (await client.get(f"/api/camera_proxy_stream/{FRONT}")).status == 503
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, FRONT)


async def test_only_web_addresses_are_asked(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, aioclient_mock: AiohttpClientMocker
) -> None:
    stream = {"url": "file:///etc/passwd", "protocol": "mjpeg", "expires": 2000000000, "detections": True}
    await setup_mower(hass, entry, FakeRpc(answers(**{"camera.stream": stream})))
    with pytest.raises(HomeAssistantError) as err:
        await async_get_image(hass, FRONT)
    assert err.value.translation_key == "camera_refused"
    assert not aioclient_mock.mock_calls


async def test_busy(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client: Any,
) -> None:
    def busy(params: Any) -> Any:
        raise RpcError("Busy", -32000, {"reason": "CAMERA_BUSY"})

    rpc = FakeRpc(answers(**{"camera.stream": busy}))
    await setup_mower(hass, entry, rpc)
    with pytest.raises(HomeAssistantError) as err:
        await async_get_image(hass, FRONT)
    assert err.value.translation_key == "camera_busy"
    # told again for a while without asking the mower each time
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, FRONT)
    assert len(streams(rpc)) == 1
    # a stream too, the mower isn't asked again for a while
    client = await hass_client()
    assert (await client.get(f"/api/camera_proxy_stream/{FRONT}")).status == 503
    assert len(streams(rpc)) == 1
    assert not aioclient_mock.mock_calls


async def test_asked_again_when_a_camera_changed(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    rpc = FakeRpc(answers())
    mower = await setup_mower(hass, entry, rpc)
    rpc.answers["camera.list"] = [{**camera, "available": True} for camera in CAMERAS]
    send(mower, "events/json", {"type": "CAMERA_CHANGED", "id": "c1", "camera": "rear"})
    await hass.async_block_till_done()
    assert hass.states.get(REAR).state == "idle"


async def test_kept_while_the_mower_is_off(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    front = hass.states.get(FRONT)
    assert front.state == STATE_UNAVAILABLE
    assert front.attributes["friendly_name"] == "OpenMower Front"
    # back on, the list is asked as soon as it's there
    mower: Mower = entry.runtime_data.mower
    mower.async_rpc = rpc  # type: ignore[method-assign]
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    assert hass.states.get(FRONT).state == "idle"
