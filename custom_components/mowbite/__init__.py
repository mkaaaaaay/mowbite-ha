"""MowBite: an OpenMower in Home Assistant."""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from . import reasons, websocket
from .app import AppSettings, AppStatus, shown_url
from .const import CONF_APP_URL, CONF_DOOR, CONF_MAP, CONF_PREFIX, CONF_SIZES, DOMAIN
from .door import Door
from .features import ACTION, APP, DATUM, RPC, SENSOR, STOP, Features
from .mower import KEY_ACCESS, KEY_ACTIONS, KEY_DOOR, KEY_LOGIN, KEY_STOP, Mower
from .planning import Planning
from .snooze import ACTION_SNOOZE_HOUR, ACTION_SNOOZE_MORNING, Snooze, next_morning

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.CAMERA,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LAWN_MOWER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# what the Home Assistant app fires when a button in a notification is pressed
EVENT_NOTIFICATION_ACTION = "mobile_app_notification_action"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# the card comes with the integration, every dashboard can use it without adding it as a resource
CARD_URL = "/mowbite"
CARD_FILE = Path(__file__).parent / "frontend" / "mowbite-card.js"
# the app's pictures and its dashboard logic next to it, loaded by the card with the same version
ART_FILES = [CARD_FILE.parent / "mowbite-art.js", CARD_FILE.parent / "mowbite-app.js"]
CARD_PATH = f"{CARD_URL}/{CARD_FILE.name}"
# the app not answering at its address this long (s) while the mower does: a repair to check the address
APP_UNREACHABLE_AFTER = 600
# the notifications' blueprint comes with the integration too (HACS has no blueprints): into Home Assistant's
# blueprints once, unless one from this repository is there already (imported by hand). Importing it again in Home
# Assistant updates it
BLUEPRINT_FILE = Path(__file__).parent / "blueprints" / "notify.yaml"
BLUEPRINT_SOURCE = "https://github.com/mkaaaaaay/mowbite-ha/blob/main/blueprints/automation/mowbite/notify.yaml"


@dataclass
class MowbiteData:
    mower: Mower
    snooze: Snooze
    app: AppSettings
    status: AppStatus
    features: Features
    planning: Planning
    # when the cards show the map: as set in the app, while driving, always or never
    map_mode: str = "app"
    # the mower's sizes set here, for when the app has none
    mower_sizes: dict | None = None


type MowbiteConfigEntry = ConfigEntry[MowbiteData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """The card and what it talks to, once for all mowers."""
    websocket.async_setup(hass)
    # MowBite OS's reasons in words, read once
    await hass.async_add_executor_job(reasons.load_bundled)
    # the card and the blueprint go with it: a change of Home Assistant's insides there leaves the mowers working
    try:
        await _async_card(hass)
    except Exception:
        _LOGGER.exception("The MowBite card couldn't be set up")
    try:
        await hass.async_add_executor_job(install_blueprint, Path(hass.config.path("blueprints", "automation")))
    except Exception:
        _LOGGER.exception("The notifications blueprint couldn't be put in place")
    return True


async def _async_card(hass: HomeAssistant) -> None:
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(CARD_FILE.parent), False)])
    # a new version of the card has a new url, so browsers don't keep the old one
    version = await hass.async_add_executor_job(
        lambda: hashlib.sha1(b"".join(f.read_bytes() for f in [CARD_FILE, *ART_FILES])).hexdigest()[:8]
    )
    url = f"{CARD_PATH}?v={version}"
    add_extra_js_url(hass, url)
    await _async_card_resource(hass, url)


def install_blueprint(folder: Path) -> None:
    """Puts the blueprint into the automations' blueprints folder, once Home Assistant made it (it fills a new one
    with its own examples first)."""
    target = folder / DOMAIN / BLUEPRINT_FILE.name
    try:
        if not folder.is_dir() or target.exists():
            return
        if any(BLUEPRINT_SOURCE in path.read_text(encoding="utf-8", errors="ignore") for path in folder.glob("**/*.yaml")):
            return
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(BLUEPRINT_FILE.read_bytes())
    except OSError as err:
        _LOGGER.warning("Can't put the notifications blueprint into %s: %s", folder, err)


async def _async_card_resource(hass: HomeAssistant, url: str | None) -> None:
    """The card as a dashboard resource too, None takes it out again.

    the extra js above is part of the start page, which the app's service worker keeps from before the integration
    was there and only renews in the background: the card would be missing there until it does. dashboards load
    their resources themselves, every time. only dashboards kept by Home Assistant, yaml ones list theirs themselves
    """
    # imported here: a change of these insides of Home Assistant leaves the rest of the integration loading
    from homeassistant.components.lovelace.const import LOVELACE_DATA
    from homeassistant.components.lovelace.resources import ResourceStorageCollection

    data = hass.data.get(LOVELACE_DATA)
    if data is None or not isinstance(data.resources, ResourceStorageCollection):
        return
    resources = data.resources
    await resources.async_get_info()
    mine = [item for item in resources.async_items() if item.get("url", "").split("?")[0] == CARD_PATH]
    if url is not None and not mine:
        await resources.async_create_item({"res_type": "module", "url": url})
        return
    keep = mine[:1] if url is not None else []
    for item in keep:
        if item["url"] != url:
            await resources.async_update_item(item["id"], {"res_type": "module", "url": url})
    for item in mine[len(keep) :]:
        await resources.async_delete_item(item["id"])


def _next_key_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    # written through to the disk before the mower gets the key, else a power cut would lock Home Assistant out
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.next_key", private=True, atomic_writes=True)


async def _async_mower(hass: HomeAssistant, entry: MowbiteConfigEntry) -> Mower:
    """The mower of an entry, with the key stored for it that it may have already."""
    username, password = entry.data.get(CONF_USERNAME), entry.data.get(CONF_PASSWORD)
    kept = entry.data.get(CONF_DOOR)
    door, renewed = Door.read(kept), isinstance(kept, dict) and kept.get("renewed") is True
    stored = await _next_key_store(hass, entry.entry_id).async_load()
    next_key = None
    if isinstance(stored, dict) and username and stored.get("username") == username and not renewed:
        key = stored.get("key")
        # the entry itself is written a moment later than this
        door = door or Door.read(stored)
        if isinstance(key, str) and key and key != password and door is not None:
            next_key = key
    mower = Mower(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        username,
        password,
        entry.data.get(CONF_PREFIX, ""),
        door if username else None,
        renewed,
        next_key,
    )

    async def keep_key(key: str) -> bool:
        if mower.door is None:
            return False
        data = {"username": username, "key": key, "port": mower.door.port, "pin": mower.door.pin}
        await _next_key_store(hass, entry.entry_id).async_save(data)
        # a write that failed is only logged there
        return await _next_key_store(hass, entry.entry_id).async_load() == data

    mower.keep_key = keep_key
    return mower


async def async_setup_entry(hass: HomeAssistant, entry: MowbiteConfigEntry) -> bool:
    """Set up one mower."""
    mower = await _async_mower(hass, entry)
    snooze = Snooze(hass, entry.entry_id)
    await snooze.async_load()
    features = Features(hass, entry.entry_id)
    await features.async_load()
    app = AppSettings(hass, entry.options.get(CONF_APP_URL))
    status = AppStatus(hass, entry.options.get(CONF_APP_URL), lambda found: features.add(APP + f for f in found))
    planning = Planning(hass, entry, mower, features)
    # on MowBite OS the schedule and the counts are the mower's own, asked once it told what it offers. what it
    # offered before counts until then: nothing is read from or saved to the app's container in between
    status.use_mower(mower.async_rpc, lambda method: planning.has(method) or features.has(RPC + method))
    planning.add_hello_listener(
        lambda: entry.async_create_background_task(hass, status.async_refresh_mower(), "mowbite status")
    )
    planning.add_openmower_listener(status.leave_mower)
    planning.add_openmower_listener(lambda: mower.notify(KEY_STOP))
    entry.runtime_data = MowbiteData(
        mower,
        snooze,
        app,
        status,
        features,
        planning,
        entry.options.get(CONF_MAP, "app"),
        entry.options.get(CONF_SIZES),
    )
    entry.async_on_unload(snooze.unload)
    # what's still waiting to be saved is saved now: written after the mower was removed, the files would be back
    entry.async_on_unload(snooze.async_flush)
    entry.async_on_unload(features.async_flush)
    entry.async_on_unload(planning.start())

    @callback
    def actions() -> None:
        # an action the mower lists at all, enabled or not, is one it has
        features.add(ACTION + action_id for action_id in mower.actions or {})

    entry.async_on_unload(mower.add_listener(KEY_ACTIONS, actions))

    @callback
    def login() -> None:
        # MowBite OS with its login on lets Home Assistant in only with a login of its own: asked for instead of
        # staying unavailable without a word
        if mower.login_needed:
            entry.async_start_reauth(hass)
        elif mower.connected and mower.door is not None:
            # another device was at its address for a while, say: nothing to ask anymore
            for flow in list(entry.async_get_active_flows(hass, {SOURCE_REAUTH})):
                hass.config_entries.flow.async_abort(flow["flow_id"])

    entry.async_on_unload(mower.add_listener(KEY_LOGIN, login))

    login_of_entry = entry.data.get(CONF_USERNAME), entry.data.get(CONF_PASSWORD)

    @callback
    def access() -> None:
        nonlocal login_of_entry
        # a login entered meanwhile isn't replaced by the one of before, the entry is about to be reloaded with it
        if mower.door is None or login_of_entry != (entry.data.get(CONF_USERNAME), entry.data.get(CONF_PASSWORD)):
            return
        login_of_entry = login_of_entry[0], mower.password
        door = {"port": mower.door.port, "pin": mower.door.pin, "renewed": mower.renewed}
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PASSWORD: mower.password, CONF_DOOR: door}
        )

    entry.async_on_unload(mower.add_listener(KEY_ACCESS, access))

    @callback
    def door_reach(gone: bool = False) -> None:
        for key, on in (("not_encrypted", mower.door_unused), ("door_shut", mower.door_shut)):
            if gone or not on:
                ir.async_delete_issue(hass, DOMAIN, f"{key}_{entry.entry_id}")
                continue
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"{key}_{entry.entry_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={"name": entry.title},
            )

    entry.async_on_unload(mower.add_listener(KEY_DOOR, door_reach))
    entry.async_on_unload(lambda: door_reach(gone=True))

    @callback
    def stop() -> None:
        if mower.takes_stop:
            features.add([STOP])

    entry.async_on_unload(mower.add_listener(KEY_STOP, stop))

    @callback
    def told() -> None:
        if mower.datum is not None:
            features.add([DATUM])
        features.add(SENSOR + sensor_id for sensor_id in mower.sensor_infos)

    entry.async_on_unload(mower.add_change_listener(told))

    issue_id = f"app_unreachable_{entry.entry_id}"

    @callback
    def app_reach() -> None:
        # a mower that's off has its MowBite off too, that's no wrong address
        since = app.failing_since
        if since is None:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
        elif mower.available and time.monotonic() - since >= APP_UNREACHABLE_AFTER:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="app_unreachable",
                translation_placeholders={"name": entry.title, "url": shown_url(app.url)},
            )

    entry.async_on_unload(app.add_reach_listener(app_reach))
    # a changed address or a removed mower starts again without it
    entry.async_on_unload(lambda: ir.async_delete_issue(hass, DOMAIN, issue_id))
    # the app may be off as well, the map then has the app's default colours until it's there
    entry.async_on_unload(await app.async_start())
    entry.async_on_unload(await status.async_start())

    # a mower that's off (winter, shed) isn't an error: the entities stay unavailable and it keeps trying
    entry.async_create_background_task(hass, mower.run(), f"mowbite {mower.host}")

    @callback
    def check(_now: datetime) -> None:
        mower.check()

    entry.async_on_unload(async_track_time_interval(hass, check, timedelta(seconds=10)))

    @callback
    def notification_action(event: Event) -> None:
        action = event.data.get("action")
        if action == ACTION_SNOOZE_HOUR + entry.entry_id:
            snooze.snooze_until(dt_util.utcnow() + timedelta(hours=1))
        elif action == ACTION_SNOOZE_MORNING + entry.entry_id:
            snooze.snooze_until(next_morning())

    entry.async_on_unload(hass.bus.async_listen(EVENT_NOTIFICATION_ACTION, notification_action))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: MowbiteConfigEntry) -> None:
    """The last mower gone, the card goes from the dashboard resources too."""
    await Features(hass, entry.entry_id).async_remove()
    await Snooze(hass, entry.entry_id).async_remove()
    await _next_key_store(hass, entry.entry_id).async_remove()
    if not any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
        try:
            await _async_card_resource(hass, None)
        except Exception:
            _LOGGER.exception("The MowBite card couldn't be taken from the dashboard resources")


async def async_unload_entry(hass: HomeAssistant, entry: MowbiteConfigEntry) -> bool:
    """Unload a mower, the background task ends with the entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        # an open card looks for the new one
        entry.runtime_data.mower.close()
    return unloaded
