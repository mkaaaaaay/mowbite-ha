"""The photo of the obstacle MowBite OS saw last."""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MowbiteConfigEntry
from .asked import Asked
from .entity import MowbiteEntity, async_add_when_there
from .features import RPC

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

OBSTACLES = "vision.obstacles.list"
OBSTACLE_PHOTO = "vision.obstacles.image"
KEY_OBSTACLES = "obstacles"
# who asks, for the mower's log
CLIENT = {"client": "ha"}
# the photo comes in pieces of at most this many bytes
PIECE = 65536
# a photo bigger than this is none of the mower's
MAX_PHOTO = 8 * 1024 * 1024


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MowbiteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_when_there(entry, async_add_entities, [(RPC + OBSTACLE_PHOTO, lambda: MowbiteObstacleImage(hass, entry))])


def newest(answer: Any) -> dict[str, Any] | None:
    """The obstacle seen last that has a photo (the list has the last seen first)."""
    obstacles = answer.get("obstacles") if isinstance(answer, dict) else None
    for item in obstacles if isinstance(obstacles, list) else []:
        image = item.get("image") if isinstance(item, dict) else None
        if isinstance(image, dict) and isinstance(image.get("name"), str) and isinstance(image.get("sha256"), str):
            return item
    return None


class MowbiteObstacleImage(MowbiteEntity, ImageEntity):
    """The photo of the obstacle seen last. Off at first: it can show people in the garden."""

    _attr_translation_key = "last_obstacle"
    _attr_entity_registry_enabled_default = False
    _attr_content_type = "image/jpeg"
    _listen = (KEY_OBSTACLES,)

    def __init__(self, hass: HomeAssistant, entry: MowbiteConfigEntry) -> None:
        MowbiteEntity.__init__(self, entry, "last_obstacle")
        ImageEntity.__init__(self, hass)
        self._entry = entry
        self._obstacles = Asked(hass, entry, OBSTACLES, KEY_OBSTACLES, ("OBSTACLE_SEEN", "OBSTACLES_CLEARED"), CLIENT)
        # the obstacle whose photo is shown, and the photo
        self._shown: dict[str, Any] | None = None
        self._photo: bytes | None = None
        # the photo being fetched, by its name and checksum
        self._fetching: tuple[str, str] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._obstacles.start()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        item = self._shown
        if item is None:
            return None
        last = item.get("last_t")
        return {
            "kind": item.get("kind"),
            "action": item.get("action"),
            "camera_id": item.get("camera_id"),
            "count": item.get("count"),
            "last_seen": dt_util.utc_from_timestamp(last).isoformat() if isinstance(last, (int, float)) else None,
        }

    async def async_image(self) -> bytes | None:
        return self._photo

    @callback
    def _update(self) -> None:
        item = newest(self._obstacles.answer)
        if item is None:
            if self._obstacles.answer is not None and self._shown is not None:
                # all of them cleared, or none has a photo any more
                self._show(None, None)
                return
        else:
            image = item["image"]
            wanted = (image["name"], image["sha256"])
            if self._shown is not None and (self._shown["image"]["name"], self._shown["image"]["sha256"]) == wanted:
                # the same photo, seen again
                self._shown = item
            elif self._fetching != wanted:
                self._fetching = wanted
                self._entry.async_create_background_task(self.hass, self._async_fetch(item), "mowbite obstacle photo")
        self.async_write_ha_state()

    async def _async_fetch(self, item: dict[str, Any]) -> None:
        image = item["image"]
        try:
            photo = await self._async_photo(image["name"], image["sha256"])
        finally:
            self._fetching = None
        if photo is not None:
            self._show(item, photo)

    async def _async_photo(self, name: str, sha256: str) -> bytes | None:
        """The photo from its pieces, None when one doesn't come or it isn't the one the list names."""
        photo = b""
        while len(photo) <= MAX_PHOTO:
            piece = await self.mower.async_ask(
                OBSTACLE_PHOTO, {**CLIENT, "name": name, "offset": len(photo), "size": PIECE}
            )
            data = piece.get("data") if isinstance(piece, dict) else None
            if not isinstance(data, str):
                return None
            if not data:
                break
            try:
                photo += base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                return None
            size = piece.get("size")
            if isinstance(size, int) and len(photo) >= size:
                break
        if hashlib.sha256(photo).hexdigest() != sha256.lower():
            _LOGGER.debug("The obstacle photo %s didn't come whole", name)
            return None
        return photo

    @callback
    def _show(self, item: dict[str, Any] | None, photo: bytes | None) -> None:
        self._shown = item
        self._photo = photo
        first = item.get("t") if item is not None else None
        if item is None:
            self._attr_image_last_updated = None
        else:
            self._attr_image_last_updated = (
                dt_util.utc_from_timestamp(first) if isinstance(first, (int, float)) else dt_util.utcnow()
            )
        self.async_write_ha_state()
