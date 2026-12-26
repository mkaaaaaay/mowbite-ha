"""The mower's cameras on MowBite OS."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.camera import CameraEntityFeature, async_get_image
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse
from webrtc_models import RTCIceCandidateInit

from custom_components.mowbite.door import Door
from custom_components.mowbite.mower import Mower, RpcError
from custom_components.mowbite.whep import Whep, fragment

from .conftest import ROBOT_STATE, send
from .test_planning import PLANNER_ANSWERS, FakeRpc, setup_mower

FRONT = "camera.openmower_front"
REAR = "camera.openmower_rear"
STEREO = "camera.openmower_stereo"
URL = "http://192.168.2.50:8889/mjpeg/front?token=abc"
WHEP = "http://192.168.2.50:8889/stereo/whep?t=abc"
SESSION = "http://192.168.2.50:8889/stereo/whep/s1"
OFFER = (
    "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\na=group:BUNDLE 0 1\r\n"
    "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\nc=IN IP4 0.0.0.0\r\na=ice-ufrag:uf\r\na=ice-pwd:pw\r\na=mid:0\r\na=recvonly\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 0.0.0.0\r\na=ice-ufrag:uf\r\na=ice-pwd:pw\r\na=mid:1\r\na=recvonly\r\n"
)
ANSWER = "v=0\r\no=- 3 4 IN IP4 192.168.2.50\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:1\r\n"
CANDIDATE = "candidate:1 1 udp 2122260223 192.168.2.10 54321 typ host"
ICE = RTCIceCandidateInit(CANDIDATE, sdp_mid="1", sdp_m_line_index=1)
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


def stream(params: dict[str, Any]) -> dict[str, Any]:
    url = WHEP if params["protocol"] == "webrtc" else URL
    return {"url": url, "protocol": params["protocol"], "expires": 2000000000, "detections": True}


def answers(**more: Any) -> dict[str, Any]:
    methods = [*PLANNER_ANSWERS["rpc.methods"], "camera.list", "camera.stream"]
    return {**PLANNER_ANSWERS, "rpc.methods": methods, "camera.list": CAMERAS, "camera.stream": stream, **more}


def streams(rpc: FakeRpc) -> list[Any]:
    return [params for method, params in rpc.calls if method == "camera.stream"]


def mower_whep(aioclient_mock: AiohttpClientMocker, **post: Any) -> None:
    """The mower's WHEP: the offer answered (or as post says), its session taking candidates and ending."""
    aioclient_mock.post(WHEP, **(post or {"status": 201, "text": ANSWER, "headers": {"Location": "/stereo/whep/s1"}}))
    aioclient_mock.patch(SESSION, status=204)
    aioclient_mock.delete(SESSION, status=200)


async def test_a_camera_for_each_the_mower_has(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    await setup_mower(hass, entry, FakeRpc(answers()))
    front = hass.states.get(FRONT)
    assert front.state == "idle"
    assert front.attributes["friendly_name"] == "OpenMower Front"
    assert front.attributes["position"] == "front"
    assert front.attributes["kind"] == "obstacle"
    # MJPEG through Home Assistant, also away from home
    assert front.attributes["supported_features"] == 0
    # one that can't stream right now
    assert hass.states.get(REAR).state == STATE_UNAVAILABLE
    # one that only gives WebRTC plays it
    stereo = hass.states.get(STEREO)
    assert stereo.state == "idle"
    assert stereo.attributes["supported_features"] == CameraEntityFeature.STREAM
    assert stereo.attributes["protocols"] == ["webrtc"]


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


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://127.0.0.1:1/",
        "http://localhost:8889/mjpeg/front",
        "http://homeassistant:8123/api/",
        "http://169.254.169.254/latest/",
        "http://0.0.0.0:8889/",
        "http://[::1]:8889/",
        "http://224.0.0.1/",
    ],
)
async def test_only_the_mowers_addresses_are_asked(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None, aioclient_mock: AiohttpClientMocker, url: str
) -> None:
    """camera.stream gives the mower's IPv4 in its network, anything else is not asked from Home Assistant's place."""
    stream = {"url": url, "protocol": "mjpeg", "expires": 2000000000, "detections": True}
    await setup_mower(hass, entry, FakeRpc(answers(**{"camera.stream": stream})))
    with pytest.raises(HomeAssistantError) as err:
        await async_get_image(hass, FRONT)
    assert err.value.translation_key == "camera_refused"
    assert not aioclient_mock.mock_calls


async def test_a_redirect_is_not_followed(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    await setup_mower(hass, entry, FakeRpc(answers()))
    response = MagicMock(status=302, headers={"Location": "http://127.0.0.1:1/"})
    session = MagicMock()
    session.get = AsyncMock(return_value=response)
    with (
        patch("custom_components.mowbite.camera.async_get_clientsession", return_value=session),
        pytest.raises(HomeAssistantError),
    ):
        await async_get_image(hass, FRONT)
    assert session.get.call_args.kwargs["allow_redirects"] is False
    response.close.assert_called_once()


async def test_encrypted_pictures(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    """Over the mower's encrypted door, each request checks its key, and nothing else is taken."""
    url = {"front": URL, "stereo": WHEP}
    rpc = FakeRpc(answers(**{"camera.stream": lambda params: {"url": url[params["id"]]}}))
    mower = await setup_mower(hass, entry, rpc)
    mower.door = Door(8443, "p" * 43)
    response = MagicMock(status=404, headers={})
    session = MagicMock()
    session.get = AsyncMock(return_value=response)
    camera = hass.data["camera"].get_entity(STEREO)
    checks = []

    @asynccontextmanager
    async def request(method: str, url: str, **kwargs: Any) -> AsyncIterator[Any]:
        checks.append((method, kwargs["ssl"].pin))
        headers = {"Location": "/stereo/whep/s1"}
        yield MagicMock(status=201, headers=headers, text=AsyncMock(return_value=ANSWER))

    for method in ("post", "patch", "delete"):
        setattr(session, method, partial(request, method))
    with patch("custom_components.mowbite.camera.async_get_clientsession", return_value=session):
        # an address without encryption isn't asked
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, FRONT)
        session.get.assert_not_awaited()
        assert streams(rpc)[-1]["tls"] is True
        url.update(front="https://192.168.2.50:8443/camera/x", stereo="https://192.168.2.50:8443/camera/stereo/whep")
        hass.data["camera"].get_entity(FRONT)._feed._failed = None
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, FRONT)
        assert session.get.call_args.kwargs["ssl"].pin == "p" * 43
        await camera.async_handle_async_webrtc_offer(OFFER, "s1", MagicMock())
        await camera.async_on_webrtc_candidate("s1", ICE)
        camera.close_webrtc_session("s1")
        await hass.async_block_till_done(wait_background_tasks=True)
    assert checks == [(method, "p" * 43) for method in ("post", "patch", "delete")]


async def test_whep_session_stays_at_the_mower(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A Location elsewhere than the mower's address gets neither candidates nor the session's end."""
    aioclient_mock.post(WHEP, status=201, text=ANSWER, headers={"Location": "http://127.0.0.1:9/s1"})
    whep = Whep(async_get_clientsession(hass), OFFER)
    assert await whep.async_answer(WHEP) == ANSWER
    await whep.async_flush()
    await whep.async_candidate(RTCIceCandidateInit(candidate=CANDIDATE, sdp_mid="1", sdp_m_line_index=1))
    await whep.async_close()
    assert [(method.upper(), str(url)) for method, url, *_ in aioclient_mock.mock_calls] == [("POST", WHEP)]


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


async def test_webrtc_from_the_mower_to_the_browser(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: Any,
) -> None:
    mower_whep(aioclient_mock)
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "camera/webrtc/offer", "entity_id": STEREO, "offer": OFFER})
    assert (await client.receive_json())["success"]
    session = (await client.receive_json())["event"]
    assert session["type"] == "session"
    assert (await client.receive_json())["event"] == {"type": "answer", "answer": ANSWER}
    assert streams(rpc) == [{"id": "stereo", "protocol": "webrtc"}]
    method, url, data, headers = aioclient_mock.mock_calls[0]
    assert (method.upper(), str(url), data, headers["Content-Type"]) == ("POST", WHEP, OFFER, "application/sdp")

    # the browser's candidates go to its session at the mower
    candidate = {"candidate": CANDIDATE, "sdpMid": "1", "sdpMLineIndex": 1}
    await client.send_json(
        {"id": 2, "type": "camera/webrtc/candidate", "entity_id": STEREO, "session_id": session["session_id"]}
        | {"candidate": candidate}
    )
    assert (await client.receive_json())["success"]
    method, url, data, headers = aioclient_mock.mock_calls[1]
    assert (method.upper(), str(url), headers["Content-Type"]) == ("PATCH", SESSION, "application/trickle-ice-sdpfrag")
    assert data == fragment(OFFER, ICE)

    # the viewer leaves: the session at the mower ends, its place is free again
    await client.send_json({"id": 3, "type": "unsubscribe_events", "subscription": 1})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    method, url, *_ = aioclient_mock.mock_calls[2]
    assert (method.upper(), str(url)) == ("DELETE", SESSION)


async def test_webrtc_busy(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: Any,
) -> None:
    def busy(params: Any) -> Any:
        raise RpcError("Busy", -32600, {"event": "CAMERA_REFUSED", "reason": "CAMERA_BUSY"})

    await setup_mower(hass, entry, FakeRpc(answers(**{"camera.stream": busy})))
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "camera/webrtc/offer", "entity_id": STEREO, "offer": OFFER})
    assert (await client.receive_json())["success"]
    assert (await client.receive_json())["event"]["type"] == "session"
    error = (await client.receive_json())["event"]
    assert (error["type"], error["code"]) == ("error", "webrtc_offer_failed")
    assert not aioclient_mock.mock_calls


async def test_no_mjpeg_of_a_webrtc_camera(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    no_connection: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client: Any,
) -> None:
    rpc = FakeRpc(answers())
    await setup_mower(hass, entry, rpc)
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, STEREO)
    client = await hass_client()
    assert (await client.get(f"/api/camera_proxy_stream/{STEREO}")).status == 503
    # the mower isn't asked for what it doesn't have
    assert not streams(rpc)
    assert not aioclient_mock.mock_calls


async def test_candidates_before_the_answer(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    answered = asyncio.Event()

    async def later(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        await answered.wait()
        return AiohttpClientMockResponse(method, url, status=201, text=ANSWER, headers={"Location": "/stereo/whep/s1"})

    mower_whep(aioclient_mock, side_effect=later)
    http = async_get_clientsession(hass)

    # passed on once the browser has the answer
    session = Whep(http, OFFER)
    task = hass.async_create_task(session.async_answer(WHEP))
    await asyncio.sleep(0)
    await session.async_candidate(ICE)
    assert len(aioclient_mock.mock_calls) == 1
    answered.set()
    assert await task == ANSWER
    assert len(aioclient_mock.mock_calls) == 1
    await session.async_flush()
    assert [call[0].upper() for call in aioclient_mock.mock_calls] == ["POST", "PATCH"]

    # a viewer that left while the mower answered: its session there ends at once
    aioclient_mock.mock_calls.clear()
    answered.clear()
    session = Whep(http, OFFER)
    task = hass.async_create_task(session.async_answer(WHEP))
    await asyncio.sleep(0)
    await session.async_candidate(ICE)
    await session.async_close()
    answered.set()
    await task
    assert [call[0].upper() for call in aioclient_mock.mock_calls] == ["POST", "DELETE"]


def test_fragment() -> None:
    assert fragment(OFFER, RTCIceCandidateInit(CANDIDATE, sdp_mid="1")) == (
        f"a=ice-ufrag:uf\r\na=ice-pwd:pw\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=mid:1\r\na={CANDIDATE}\r\n"
    )
    # by its place when the browser names no mid
    assert "a=mid:0" in fragment(OFFER, RTCIceCandidateInit(CANDIDATE))
    # one of a media the offer doesn't have
    assert fragment(OFFER, RTCIceCandidateInit(CANDIDATE, sdp_mid="7")) is None
    assert fragment(OFFER, RTCIceCandidateInit(CANDIDATE, sdp_m_line_index=5)) is None
