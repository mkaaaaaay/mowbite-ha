"""The mower's cameras on MowBite OS: the live picture through Home Assistant, as MJPEG from the mower."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import aiomqtt
from aiohttp import web
from homeassistant.components.camera import Camera
from homeassistant.const import CONTENT_TYPE_MULTIPART
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import MowbiteConfigEntry
from .asked import Asked
from .const import DOMAIN
from .entity import MowbiteEntity, unique_id
from .mower import CannotConnect, RpcError

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

CAMERA_LIST = "camera.list"
CAMERA_STREAM = "camera.stream"
KEY_CAMERAS = "cameras"
KEY = "camera_"
# a still is the newest picture of the stream while one runs, otherwise one is taken and kept this long (s)
STILL_FOR = 10
# a stream that couldn't be opened isn't asked for again before this long (s)
REFUSED_FOR = 10
TIMEOUT = 10
# a stream runs as long as someone watches, only connecting and each read have a limit
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=TIMEOUT, sock_read=TIMEOUT)
# the protocol passed on here, and its content type
PROTOCOL = "mjpeg"
MJPEG = "multipart/x-mixed-replace"
BOUNDARY = "frame"
# a part bigger than this is no picture of these cameras
MAX_PICTURE = 8 * 1024 * 1024


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MowbiteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    cameras = Asked(hass, entry, CAMERA_LIST, KEY_CAMERAS, ("CAMERA_CHANGED",))
    added: set[str] = set()

    @callback
    def add(names: dict[str, str | None]) -> None:
        new = [camera_id for camera_id in names if camera_id not in added]
        added.update(new)
        if new:
            async_add_entities([MowbiteCamera(hass, entry, cameras, i, names[i]) for i in new])

    # the cameras seen before are there at once, also while the mower is off
    prefix = unique_id(entry, KEY)
    add(
        {
            item.unique_id.removeprefix(prefix): item.original_name
            for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            if item.domain == "camera" and item.unique_id.startswith(prefix)
        }
    )
    # new ones of each list, added before the entities hear of it
    entry.async_on_unload(
        entry.runtime_data.mower.add_listener(
            KEY_CAMERAS, lambda: add({i: _name(item) for i, item in found(cameras).items()})
        )
    )
    cameras.start()


def found(cameras: Asked) -> dict[str, dict[str, Any]]:
    """The cameras of the last list by their id."""
    answer = cameras.answer if isinstance(cameras.answer, list) else []
    return {
        item["id"]: item for item in answer if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    }


def _name(item: dict[str, Any]) -> str | None:
    name = item.get("name")
    return (name.strip() or None) if isinstance(name, str) else None


async def next_picture(content: aiohttp.StreamReader) -> bytes | None:
    """The next JPEG of an MJPEG stream, each part with its own Content-Length; None at its end."""
    length: int | None = None
    while line := await content.readline():
        text = line.strip().lower()
        if text.startswith(b"content-length:"):
            try:
                length = int(text.split(b":", 1)[1])
            except ValueError:
                length = None
        elif not text and length is not None:
            if not 0 < length <= MAX_PICTURE:
                return None
            picture = await content.readexactly(length)
            return picture if picture.startswith(b"\xff\xd8") else None
    return None


class Feed:
    """One stream of a camera from the mower, shared by everyone watching it here: the mower has two places for all
    its viewers, the app's included. It ends when the last one leaves."""

    def __init__(self, hass: HomeAssistant, entry: MowbiteConfigEntry, url: Callable[[], Awaitable[str]]) -> None:
        self._hass = hass
        self._entry = entry
        self._url = url
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._viewers: set[asyncio.Queue[bytes | None]] = set()
        # the newest picture and when it came (monotonic)
        self.last: tuple[bytes, float] | None = None
        # why the last stream couldn't be opened and when, told again for a while instead of asking the mower each time
        self._failed: tuple[HomeAssistantError, float] | None = None

    async def watch(self) -> asyncio.Queue[bytes | None]:
        """Each picture from now on, None when the stream ended. Raises HomeAssistantError when it can't be opened."""
        queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=2)
        async with self._lock:
            if self._task is None:
                if self._failed is not None and time.monotonic() - self._failed[1] < REFUSED_FOR:
                    raise self._failed[0]
                try:
                    response = await self._open()
                except HomeAssistantError as err:
                    self._failed = (err, time.monotonic())
                    raise
                self._failed = None
                # a stream that ends keeps its own viewers, whoever comes after gets a new one
                self._viewers = {queue}
                self._task = self._entry.async_create_background_task(
                    self._hass, self._read(response, self._viewers), "mowbite camera", eager_start=False
                )
            else:
                self._viewers.add(queue)
            return queue

    async def _open(self) -> aiohttp.ClientResponse:
        url = await self._url()
        try:
            response = await async_get_clientsession(self._hass).get(url, timeout=STREAM_TIMEOUT)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_no_picture") from err
        # only a stream of pictures is read, whatever else the address gives is not
        if response.status != 200 or not response.headers.get("Content-Type", "").startswith(MJPEG):
            response.close()
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_no_picture")
        return response

    @callback
    def leave(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._viewers.discard(queue)
        if not self._viewers and self._task is not None:
            self._task.cancel()
            self._task = None

    async def _read(self, response: aiohttp.ClientResponse, viewers: set[asyncio.Queue[bytes | None]]) -> None:
        content = response.content
        try:
            while (picture := await next_picture(content)) is not None:
                self.last = (picture, time.monotonic())
                for queue in list(viewers):
                    _put(queue, picture)
        except (aiohttp.ClientError, TimeoutError, ValueError, EOFError) as err:
            _LOGGER.debug("Camera stream ended: %s", err)
        finally:
            response.close()
            for queue in list(viewers):
                _put(queue, None)
            if viewers is self._viewers:
                self._task = None


def _put(queue: asyncio.Queue[bytes | None], picture: bytes | None) -> None:
    # a viewer that's slow misses pictures rather than falling behind
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(picture)


class MowbiteCamera(MowbiteEntity, Camera):
    """One of the mower's cameras, its picture passed on as it comes."""

    _listen = (KEY_CAMERAS,)

    def __init__(
        self, hass: HomeAssistant, entry: MowbiteConfigEntry, cameras: Asked, camera_id: str, name: str | None
    ) -> None:
        MowbiteEntity.__init__(self, entry, KEY + camera_id)
        Camera.__init__(self)
        self._cameras = cameras
        self._id = camera_id
        self._attr_name = name or camera_id
        self._feed = Feed(hass, entry, self._async_url)

    @property
    def _info(self) -> dict[str, Any] | None:
        return found(self._cameras).get(self._id)

    @property
    def available(self) -> bool:
        # passed on here is MJPEG, a camera that only gives WebRTC can't be shown
        info = self._info or {}
        protocols = info.get("protocols")
        return (
            self.mower.available
            and info.get("available") is True
            and isinstance(protocols, list)
            and PROTOCOL in protocols
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        info = self._info
        if info is None:
            return None
        return {key: info.get(key) for key in ("kind", "position", "width", "height", "detections")}

    @callback
    def _update(self) -> None:
        if (info := self._info) is not None:
            self._attr_name = _name(info) or self._id
        self.async_write_ha_state()

    async def _async_url(self) -> str:
        """The address of one stream of this camera, to be connected to within a few seconds."""
        try:
            result = await self.mower.async_rpc(CAMERA_STREAM, {"id": self._id, "protocol": PROTOCOL})
        except RpcError as err:
            reason = err.data.get("reason") if isinstance(err.data, dict) else None
            key = "camera_busy" if reason == "CAMERA_BUSY" else "camera_refused"
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key=key) from err
        except (CannotConnect, TimeoutError, aiomqtt.MqttError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_connected") from err
        url = result.get("url") if isinstance(result, dict) else None
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_refused")
        return url

    async def handle_async_mjpeg_stream(self, request: web.Request) -> web.StreamResponse | None:
        try:
            queue = await self._feed.watch()
        except HomeAssistantError as err:
            _LOGGER.debug("No stream of camera %s: %s", self._id, err)
            raise web.HTTPServiceUnavailable from err
        try:
            response = web.StreamResponse()
            response.content_type = CONTENT_TYPE_MULTIPART.format(BOUNDARY)
            await response.prepare(request)
            while (picture := await queue.get()) is not None:
                head = b"--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % (
                    BOUNDARY.encode(),
                    len(picture),
                )
                await response.write(head + picture + b"\r\n")
            return response
        finally:
            self._feed.leave(queue)

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        if not self.available:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_refused")
        if (last := self._feed.last) is not None and time.monotonic() - last[1] < STILL_FOR:
            return last[0]
        return await self._async_still()

    async def _async_still(self) -> bytes:
        queue = await self._feed.watch()
        try:
            async with asyncio.timeout(TIMEOUT):
                picture = await queue.get()
        except TimeoutError:
            picture = None
        finally:
            self._feed.leave(queue)
        if picture is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_no_picture")
        return picture
