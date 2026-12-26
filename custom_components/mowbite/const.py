"""Constants for MowBite."""

import json
from pathlib import Path
from typing import Any

DOMAIN = "mowbite"

CONF_PREFIX = "prefix"
# the mower's encrypted door once Home Assistant came by it: port, pin (its key's hash) and whether the login's key
# was renewed since, the one before went out unencrypted or was typed in (renewed)
CONF_DOOR = "door"
# where the MowBite app runs, for its colours and symbols on the map (optional)
CONF_APP_URL = "app_url"
# when the card shows the map, unless the card itself says otherwise
CONF_MAP = "map"
MAP_MODES = ["app", "auto", "always", "never"]
# the mower's sizes for drawing its body and the strip its blade cuts, as MowBite's settings have them (m)
CONF_MOWER = "mower"
CONF_SIZES = "mower_sizes"
SIZE_KEYS = ["width", "front", "rear", "blade", "bladeAhead", "bladeOffset"]
# the widest blade MowBite takes, more than any mower running OpenMower cuts
MAX_BLADE = 0.4


def _models() -> dict[str, dict[str, Any]]:
    """The mower models MowBite knows, by the option's value (the app's key with underscores): the app's own table,
    written into mower_models.json when its pictures are built (scripts/build-art.mjs). The app is where it's kept"""
    table = json.loads((Path(__file__).parent / "mower_models.json").read_text(encoding="utf-8"))
    return {model["key"].replace("-", "_"): model for model in table["models"]}


_MODELS = _models()
# each model's sizes and the name it's picked by
MOWER_MODELS: dict[str, dict[str, float]] = {key: model["sizes"] for key, model in _MODELS.items()}
MOWER_LABELS: dict[str, str] = {key: model["label"] for key, model in _MODELS.items()}

# the break level of MowBite OS's interface this integration speaks (system.info's api_break). On a mower with another
# one, something it reads or sends may mean something else
OS_API_BREAK = 1

DEFAULT_PORT = 1883
DEFAULT_NAME = "OpenMower"
