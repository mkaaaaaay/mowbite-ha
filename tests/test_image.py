"""The photo of the obstacle MowBite OS saw last."""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.image import async_get_image
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mowbite.mower import Mower

from .conftest import ROBOT_STATE, send
from .test_planning import PLANNER_ANSWERS, FakeRpc, setup_mower

PHOTO_ENTITY = "image.openmower_last_obstacle"
OLD = b"\xff\xd8 a cat \xff\xd9"
NEW = b"\xff\xd8" + bytes(range(256)) * 400 + b"\xff\xd9"


def entry_of(obstacle_id: int, photo: bytes | None, last_t: int, kind: str = "ANIMAL") -> dict[str, Any]:
    image = None
    if photo is not None:
        box = {"x": 1, "y": 2, "w": 3, "h": 4}
        name = f"o{obstacle_id}.jpg"
        image = {
            "name": name,
            "sha256": hashlib.sha256(photo).hexdigest(),
            "bytes": len(photo),
            "width": 640,
            "height": 480,
            "box": box,
        }
    return {
        "id": obstacle_id,
        "t": last_t - 60,
        "last_t": last_t,
        "count": 1,
        "x": 1.0,
        "y": 2.0,
        "r": 0.2,
        "kind": kind,
        "class": "cat",
        "confidence": 0.9,
        "camera_id": "front",
        "action": "stopped",
        "keep_out_r": None,
        "left_out": None,
        "image": image,
    }


class Photos:
    """vision.obstacles.image: the photos by their name, in pieces."""

    def __init__(self, photos: dict[str, bytes]) -> None:
        self.photos = photos

    def __call__(self, params: dict[str, Any]) -> dict[str, Any]:
        photo = self.photos[params["name"]]
        offset = params.get("offset", 0)
        piece = photo[offset : offset + params.get("size", 65536)]
        return {
            "data": base64.b64encode(piece).decode(),
            "offset": offset,
            "size": len(photo),
            "sha256": hashlib.sha256(photo).hexdigest(),
            "type": "image/jpeg",
        }


def answers(obstacles: list[dict[str, Any]], photos: Photos) -> dict[str, Any]:
    methods = [*PLANNER_ANSWERS["rpc.methods"], "vision.obstacles.list", "vision.obstacles.image"]
    listed = {
        "obstacles": obstacles,
        "limit": {"entries": 50, "bytes": 1000000, "days": 30},
        "mode": "stop",
        "photos": True,
    }
    return {
        **PLANNER_ANSWERS,
        "rpc.methods": methods,
        "vision.obstacles.list": listed,
        "vision.obstacles.image": photos,
    }


async def photo_mower(hass: HomeAssistant, entry: MockConfigEntry, rpc: FakeRpc) -> Mower:
    """Set up, the photo switched on (it's off at first) and set up again."""
    await setup_mower(hass, entry, rpc)
    registry = er.async_get(hass)
    assert registry.async_get(PHOTO_ENTITY).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    registry.async_update_entity(PHOTO_ENTITY, disabled_by=None)
    with patch.object(Mower, "async_rpc", rpc):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    mower = entry.runtime_data.mower
    mower.async_rpc = rpc  # type: ignore[method-assign]
    mower._connected = True
    send(mower, "robot_state/json", ROBOT_STATE)
    await hass.async_block_till_done()
    return mower


async def test_the_newest_with_a_photo(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    photos = Photos({"o1.jpg": OLD, "o2.jpg": NEW})
    # last seen first: one without a photo, then the newest with one
    rpc = FakeRpc(answers([entry_of(3, None, 3000), entry_of(2, NEW, 2000), entry_of(1, OLD, 1000)], photos))
    mower = await photo_mower(hass, entry, rpc)
    state = hass.states.get(PHOTO_ENTITY)
    assert state.attributes["kind"] == "ANIMAL"
    assert state.attributes["action"] == "stopped"
    assert (await async_get_image(hass, PHOTO_ENTITY)).content == NEW
    # bigger than a piece: asked in pieces
    pieces = [params for method, params in rpc.calls if method == "vision.obstacles.image"]
    assert [p["offset"] for p in pieces] == [0, 65536]
    assert all(p["client"] == "ha" for p in pieces)

    # all cleared: no photo any more
    rpc.answers["vision.obstacles.list"]["obstacles"] = []
    send(mower, "events/json", {"type": "OBSTACLES_CLEARED", "id": "e1", "obstacle_id": None})
    await hass.async_block_till_done()
    assert hass.states.get(PHOTO_ENTITY).state == "unknown"
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, PHOTO_ENTITY)


async def test_no_photo_of_mowbite_os_on_openmower(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    rpc = FakeRpc(answers([entry_of(1, OLD, 1000)], Photos({"o1.jpg": OLD})))
    rpc.answers["rpc.methods"].append("system.info")
    rpc.answers["system.info"] = {"name": "mowbite-os", "api_break": 1}
    mower = await photo_mower(hass, entry, rpc)
    assert (await async_get_image(hass, PHOTO_ENTITY)).content == OLD
    rpc.answers = dict(PLANNER_ANSWERS)
    send(mower, "events/json", {"type": "BOOTED", "id": "b1"})
    await hass.async_block_till_done()
    assert hass.states.get(PHOTO_ENTITY).attributes.get("kind") is None
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, PHOTO_ENTITY)


async def test_a_new_one_seen(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    photos = Photos({"o1.jpg": OLD, "o2.jpg": NEW})
    rpc = FakeRpc(answers([entry_of(1, OLD, 1000)], photos))
    mower = await photo_mower(hass, entry, rpc)
    assert (await async_get_image(hass, PHOTO_ENTITY)).content == OLD
    before = hass.states.get(PHOTO_ENTITY).state
    rpc.answers["vision.obstacles.list"]["obstacles"] = [entry_of(2, NEW, 2000, "PERSON"), entry_of(1, OLD, 1000)]
    send(mower, "events/json", {"type": "OBSTACLE_SEEN", "id": "e2", "obstacle_id": 2, "kind": "PERSON"})
    await hass.async_block_till_done()
    state = hass.states.get(PHOTO_ENTITY)
    assert state.state != before
    assert state.attributes["kind"] == "PERSON"
    assert (await async_get_image(hass, PHOTO_ENTITY)).content == NEW


async def test_a_photo_that_isnt_whole_isnt_shown(
    hass: HomeAssistant, entry: MockConfigEntry, no_connection: None
) -> None:
    listed = entry_of(1, OLD, 1000)
    rpc = FakeRpc(answers([listed], Photos({"o1.jpg": b"\xff\xd8 something else \xff\xd9"})))
    await photo_mower(hass, entry, rpc)
    assert hass.states.get(PHOTO_ENTITY).state == "unknown"


async def test_openmower_has_none(hass: HomeAssistant, entry: MockConfigEntry, no_connection: None) -> None:
    await setup_mower(hass, entry, FakeRpc(PLANNER_ANSWERS))
    assert er.async_get(hass).async_get(PHOTO_ENTITY) is None
