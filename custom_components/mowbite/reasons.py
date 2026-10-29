"""MowBite OS's events in words, the same as the MowBite app says them: reasons.json, built from the app's own texts.

A fixed reason name (MOWING_REFUSED with BATTERY_LOW, STATE PAUSED with POSE_LOST ...) comes with its numbers as fields
of their own. The file has a head per event type and a text per reason, each as variants tried from the top, the first
one whose when and unless hold counts. Texts take the event's fields ({battery_voltage:1} with one decimal). Without the
file, or with one of another schema, nothing is known here and the event's own message goes instead.
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)

SCHEMA = 1
BUNDLED = Path(__file__).parent / "reasons.json"
SEVERITIES = ("info", "warning", "error")

_FIELD = re.compile(r"\{(\w+)(?::(\d+))?\}")

# what the app leaves out of an emergency stop's reasons when the file doesn't say (emergencyText): the latch only
# holds it until it's reset, and of two that say the same the more telling one
HIDE = ("LATCH",)
HIDE_WITH = {"LIFT": "LIFT_MULTIPLE", "COLLISION": "COLLISION_MULTIPLE", "HIGH_LEVEL": "MOWER_RPM_TIMEOUT"}


def _same(value: Any, wanted: Any) -> bool:
    """Equal and of the same kind: a bool isn't a number here, 1 and 1.0 are the same number."""
    if isinstance(value, bool) or isinstance(wanted, bool):
        return isinstance(value, bool) and isinstance(wanted, bool) and value == wanted
    if isinstance(value, (int, float)) and isinstance(wanted, (int, float)):
        return value == wanted
    return type(value) is type(wanted) and value == wanted


def _holds(conditions: Any, event: dict[str, Any]) -> bool:
    """All of the conditions hold: a field's value, or {"present": true|false}."""
    if not isinstance(conditions, dict):
        return True
    for key, wanted in conditions.items():
        if isinstance(wanted, dict) and "present" in wanted:
            if (event.get(key) is not None) != bool(wanted["present"]):
                return False
        elif not _same(event.get(key), wanted):
            return False
    return True


def _matches(variant: dict[str, Any], event: dict[str, Any]) -> bool:
    if "when" in variant and not _holds(variant["when"], event):
        return False
    return not ("unless" in variant and isinstance(variant["unless"], dict) and _holds(variant["unless"], event))


def _first(variants: Any, event: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(variants, dict):
        variants = [variants]
    for variant in variants if isinstance(variants, list) else []:
        if isinstance(variant, dict) and _matches(variant, event):
            return variant
    return None


def _number(value: float, digits: int | None, lang: str) -> str:
    text = f"{value:.{digits}f}" if digits is not None else str(value)
    return text.replace(".", ",") if lang == "de" else text


def fill(template: str, values: dict[str, Any], lang: str) -> str:
    """The template with the values in it: {name} as it is, {name:n} with n decimals, ? for one that's missing."""

    def one(match: re.Match[str]) -> str:
        value = values.get(match[1])
        digits = int(match[2]) if match[2] is not None else None
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return "?"
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return _number(value, digits, lang)
        return str(value)

    return _FIELD.sub(one, template)


def readable(name: str) -> str:
    return name.replace("_", " ").lower()


class Reasons:
    """What reasons.json says, empty without it."""

    def __init__(self, data: Any = None) -> None:
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            data = {}
        self.version: str | None = data.get("version") if isinstance(data.get("version"), str) else None
        self._events: dict[str, Any] = data.get("events") if isinstance(data.get("events"), dict) else {}
        self._reasons: dict[str, Any] = data.get("reasons") if isinstance(data.get("reasons"), dict) else {}
        self._wrappers: dict[str, Any] = data.get("wrappers") if isinstance(data.get("wrappers"), dict) else {}
        self._fallback: dict[str, Any] = data.get("fallback") if isinstance(data.get("fallback"), dict) else {}
        bits = data.get("emergency_bits") if isinstance(data.get("emergency_bits"), dict) else {}
        self._bits = {int(i): name for i, name in bits.items() if str(i).isdigit() and isinstance(name, str)}
        self._bit_texts: dict[str, Any] = (
            data.get("emergency_text") if isinstance(data.get("emergency_text"), dict) else {}
        )
        hide = data.get("emergency_hide")
        self._hide = tuple(hide) if isinstance(hide, list) else HIDE if self._bits else ()
        hide_with = data.get("emergency_hide_with")
        self._hide_with = hide_with if isinstance(hide_with, dict) else HIDE_WITH if self._bits else {}

    def __bool__(self) -> bool:
        return bool(self._events or self._reasons)

    @classmethod
    def load(cls, path: Path = BUNDLED) -> Reasons:
        """The file, read once at start (blocking, from an executor)."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as err:
            _LOGGER.warning("Can't read %s: %s", path, err)
            return cls()
        reasons = cls(data)
        if not reasons:
            _LOGGER.warning("%s has schema %s, %s is read here", path.name, data.get("schema"), SCHEMA)
        return reasons

    def knows(self, event_type: str) -> bool:
        return isinstance(self._events.get(event_type), dict)

    @staticmethod
    def _text(variant: dict[str, Any], lang: str) -> str | None:
        text = variant.get(lang, variant.get("en"))
        return text if isinstance(text, str) else None

    def reason_text(self, name: str, event: dict[str, Any], lang: str) -> str | None:
        """A reason in words with the event's numbers, wrapped the way its name says, None when it isn't known."""
        variant = _first(self._reasons.get(name), event)
        template = self._text(variant, lang) if variant else None
        if template is None:
            return None
        text = fill(template, event, lang)
        prefix = max((p for p in self._wrappers if name.startswith(p)), key=len, default=None)
        wrapper = _first(self._wrappers[prefix], event) if prefix else None
        wrapped = self._text(wrapper, lang) if wrapper else None
        return fill(wrapped, {**event, "text": text}, lang) if wrapped else text

    def emergency_text(self, code: Any, lang: str) -> str | None:
        """The reasons in an emergency stop's bits in words, None without any to tell."""
        if not isinstance(code, int) or isinstance(code, bool) or code <= 0 or not self._bits:
            return None
        names = [name for i, name in sorted(self._bits.items()) if code & (1 << i)]
        shown = [
            name
            for name in names
            if name not in self._hide and not (name in self._hide_with and self._hide_with[name] in names)
        ]
        words = []
        for name in shown:
            text = self._bit_texts.get(name)
            words.append(
                self._text(text, lang) if isinstance(text, dict) and self._text(text, lang) else readable(name)
            )
        return ", ".join(words) or None

    def describe(self, event: dict[str, Any], lang: str) -> tuple[str, str | None] | None:
        """The event in words and how bad it is as the file says, None for a type it doesn't have.

        The event's own severity goes first, the caller takes it before this one."""
        entry = self._events.get(str(event.get("type")))
        if not isinstance(entry, dict):
            return None
        variant = _first(entry.get("variants"), event)
        if variant is None or self._text(variant, lang) is None:
            return None
        head = fill(self._text(variant, lang) or "", event, lang)
        severity = variant.get("severity", entry.get("severity"))
        severity = severity if severity in SEVERITIES else None
        reason = event.get("reason")
        if variant.get("with_reason") is False:
            return head, severity
        if variant.get("reason_is") == "emergency_bits":
            why = self.emergency_text(reason, lang)
            if why is None:
                code = self._fallback.get("emergency_code")
                if isinstance(reason, int) and not isinstance(reason, bool) and reason > 0 and isinstance(code, dict):
                    return fill(self._text(code, lang) or "", {"n": reason}, lang), severity
                return head, severity
        elif isinstance(reason, str) and reason:
            why = self.reason_text(reason, event, lang)
            if why is None:
                message = event.get("message")
                use_message = self._fallback.get("unknown", "message") == "message"
                why = message if use_message and isinstance(message, str) and message else readable(reason)
        else:
            return head, severity
        join = entry.get("join") if isinstance(entry.get("join"), dict) else self._fallback.get("join")
        template = self._text(join, lang) if isinstance(join, dict) else None
        return fill(template or "{head}: {reason}", {"head": head, "reason": why}, lang), severity


_loaded = Reasons()


def loaded() -> Reasons:
    """The bundled file once async_load has read it, empty before."""
    return _loaded


def load_bundled() -> Reasons:
    global _loaded
    _loaded = Reasons.load()
    return _loaded
