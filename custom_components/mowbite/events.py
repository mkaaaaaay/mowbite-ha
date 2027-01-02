"""What an OpenMower event means, the same way the MowBite app reads them (src/lib/events.ts)."""

from __future__ import annotations

import re
from typing import Any

from .mower import PAUSE_REASON, finite_number
from .reasons import SEVERITIES, Reasons, decimal, loaded, readable

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

# the event types the event entity fires, everything else (STATE, BLADES, GPS while parked) only feeds the state
EVENT_TYPES = [
    "undocked",
    "area_started",
    "area_skipped",
    "heading_home",
    "docked",
    "job_complete",
    "job_reset",
    "fully_charged",
    "gps_lost",
    "docking_retry",
    "docking_failed",
    "undocking_failed",
    "navigation_error",
    "mow_motor_spinup_failed",
    "emergency",
    "emergency_cleared",
    "booted",
    "shutdown",
    # MowBite OS: why it didn't start, why it paused, the position jumping back after a gap
    "mowing_refused",
    "paused",
    "position_jump",
    # MowBite OS: its obstacle detection stopped seeing or sees again, and a job that started without it seeing
    "obstacle_sight",
    "started_without_sight",
    # MowBite OS: the mower moved or carried off from its dock, the alarm cleared, its mobile connection changed
    "alarm",
    "alarm_cleared",
    "cellular",
    # MowBite OS: the obstacle detection gets no status while a job runs, or gets it again
    "obstacle_status_missing",
    # MowBite OS: the month's mobile data reached 80 % of the limit or the limit
    "cellular_limit",
    # MowBite OS: docking drove back onto the line, the station seems moved, its contacts want a look
    "docking_realign",
    "dock_moved",
    "dock_contacts_check",
    # MowBite OS: the updater switches back to OpenMower
    "openmower_switch",
    # MowBite OS: a piece of a path left out (the position lost there again and again, or by the user), mowed later
    "piece_left_out",
    "piece_mowed",
    # MowBite OS: someone of the app talks over the mower's speaker, and stopped
    "talk_started",
    "talk_ended",
    # MowBite OS: mowing stands before a path backwards until the sensor behind the mower sees
    "waiting_for_sight",
    # MowBite OS: charging stopped on the dock, or only a small current flows (battery cold or deeply discharged)
    "charging_lost",
    "charging_slow",
    # MowBite OS: a kernel update didn't stay, the mower runs the kernel from before
    "kernel_fell_back",
    # MowBite OS: new firmware on one of the mower's boards runs and is tested, or didn't get through
    "firmware_updated",
    "firmware_failed",
    # MowBite OS: the theft alarm turned on or off, paused, its settings or its code changed
    "alarm_settings",
]

# what an event of MowBite OS carries around its reason, the rest of its fields are the reason's numbers
ENVELOPE = {"id", "t", "type", "x", "y", "job_id", "session_id", "message", "severity", "resume", "reason", "state"}

# why it heads home, from the reason mower_logic gives (mower_logic.cpp): "Manual pause", "Battery voltage critical:
# 23.1 V", "Battery average voltage low: 24.2 V", "Mow motor over temp: 71 °C", "Rain detected"
HOME_PAUSED = "paused"
HOME_BATTERY = "battery"
HOME_HOT = "hot"
HOME_RAIN = "rain"
HOME_OTHER = "other"

_NUMBER = re.compile(r"-?\d+(\.\d+)?")

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "undocked": "Left the dock",
        "area_started": 'Mowing "{area}"',
        "area_started_unnamed": "Mowing an unnamed area",
        "area_skipped": "Area skipped",
        "area_skipped_named": 'Area "{area}" skipped',
        "home": "Heading home",
        "home_reason": "Heading home: {reason}",
        "home_paused": "Heading home: paused by you",
        "home_battery": "Heading home to charge: battery low",
        "home_battery_v": "Heading home to charge: battery low ({v} V)",
        "home_hot": "Heading home: mow motor too hot",
        "home_hot_t": "Heading home: mow motor too hot ({t} °C)",
        "home_rain": "Heading home: rain",
        "docked": "Docked",
        "job_complete": "All areas done",
        "job_reset": "Interrupted job dropped, the next start begins from the start",
        "fully_charged": "Fully charged",
        "fully_charged_v": "Fully charged ({v} V)",
        "gps_lost": "GPS lost",
        "docking_retry": "Docking retry {n} ({reason})",
        "docking_failed": "Docking failed after {n} tries ({reason})",
        "undocking_failed": "Leaving the dock failed",
        "undocking_failed_reason": "Leaving the dock failed ({reason})",
        "navigation_error": "Navigation error",
        "mow_motor_spinup_failed": "Mow motor didn't start",
        "emergency": "Emergency stop",
        "emergency_code": "Emergency stop (code {code})",
        "emergency_spinup": "Emergency stop: the mow motor didn't start",
        "emergency_cleared": "Emergency cleared",
        "booted": "Mower started",
        "shutdown": "Shut down",
        "mowing_refused": "Mowing not started",
        "paused": "Paused",
        "position_jump": "Position jumped",
        "obstacle_sight": "Obstacle detection can't see",
        "obstacle_sight_back": "Obstacle detection sees again",
        "started_without_sight": "Mowing started while obstacle detection can't see",
        "alarm": "Alarm",
        "alarm_cleared": "Alarm cleared",
        "cellular": "Mobile connection changed",
        "obstacle_status_missing": "Obstacle detection not reporting",
        "obstacle_status_back": "Obstacle detection reports again",
        "cellular_limit": "Mobile data limit",
        "docking_realign": "Docking: lining up again",
        "dock_moved": "Dock moved?",
        "dock_contacts_check": "Check the charging contacts",
        "openmower_switch": "Going back to OpenMower",
        "piece_left_out": "Piece left out",
        "piece_mowed": "Piece left out mowed",
        "left_out_one": "1 piece left out",
        "left_out": "{n} pieces left out",
        "talk_started": "Someone talks over the mower's speaker",
        "talk_ended": "Talking over the speaker ended",
        "waiting_for_sight": "Waiting for the sensor behind to see",
        "charging_lost": "Not charging",
        "charging_slow": "Charging only slowly (battery cold or deeply discharged)",
        "kernel_fell_back": "Kernel went back",
        "firmware_updated": "Firmware updated",
        "firmware_failed": "Firmware update failed",
        "alarm_settings": "Alarm settings changed",
        "reason_path_failed": "couldn't follow the path",
        "reason_approach_failed": "approach failed",
        "reason_dock_failed": "no contact with the charger",
        "reason_no_gps": "no GPS fix",
        "stop_at_rest": "The mower is idle, so the emergency stop didn't lock it. It can still start on its schedule. "
        "Press STOP at the mower before you work on it.",
        "snooze_hour": "Snooze 1 h",
        "snooze_morning": "Until tomorrow morning",
    },
    "de": {
        "undocked": "Dock verlassen",
        "area_started": "Mäht „{area}“",
        "area_started_unnamed": "Mäht eine Fläche ohne Namen",
        "area_skipped": "Fläche übersprungen",
        "area_skipped_named": "Fläche „{area}“ übersprungen",
        "home": "Fährt nach Hause",
        "home_reason": "Fährt nach Hause: {reason}",
        "home_paused": "Heimfahrt: von dir pausiert",
        "home_battery": "Zum Laden heim: Akku niedrig",
        "home_battery_v": "Zum Laden heim: Akku niedrig ({v} V)",
        "home_hot": "Heimfahrt: Mähmotor zu heiß",
        "home_hot_t": "Heimfahrt: Mähmotor zu heiß ({t} °C)",
        "home_rain": "Heimfahrt: Regen",
        "docked": "Angedockt",
        "job_complete": "Alle Flächen fertig",
        "job_reset": "Unterbrochener Job verworfen, der nächste Start beginnt von vorne",
        "fully_charged": "Voll geladen",
        "fully_charged_v": "Voll geladen ({v} V)",
        "gps_lost": "GPS verloren",
        "docking_retry": "Andock-Versuch {n} ({reason})",
        "docking_failed": "Andocken nach {n} Versuchen fehlgeschlagen ({reason})",
        "undocking_failed": "Abdocken fehlgeschlagen",
        "undocking_failed_reason": "Abdocken fehlgeschlagen ({reason})",
        "navigation_error": "Navigationsfehler",
        "mow_motor_spinup_failed": "Mähmotor lief nicht an",
        "emergency": "Notaus",
        "emergency_code": "Notaus (Code {code})",
        "emergency_spinup": "Notaus: Mähmotor lief nicht an",
        "emergency_cleared": "Notaus aufgehoben",
        "booted": "Mäher gestartet",
        "shutdown": "Heruntergefahren",
        "mowing_refused": "Mähen nicht gestartet",
        "paused": "Pausiert",
        "position_jump": "Position gesprungen",
        "obstacle_sight": "Hinderniserkennung sieht nichts",
        "obstacle_sight_back": "Hinderniserkennung sieht wieder",
        "started_without_sight": "Mähen gestartet, die Hinderniserkennung sieht nichts",
        "alarm": "Alarm",
        "alarm_cleared": "Alarm aufgehoben",
        "cellular": "Mobilfunkverbindung geändert",
        "obstacle_status_missing": "Hinderniserkennung meldet sich nicht",
        "obstacle_status_back": "Hinderniserkennung meldet sich wieder",
        "cellular_limit": "Mobilfunk-Datenlimit",
        "docking_realign": "Andocken: neu ausrichten",
        "dock_moved": "Dock verschoben?",
        "dock_contacts_check": "Ladekontakte prüfen",
        "openmower_switch": "Zurück zu OpenMower",
        "piece_left_out": "Stück ausgelassen",
        "piece_mowed": "Ausgelassenes Stück nachgemäht",
        "left_out_one": "1 Stück ausgelassen",
        "left_out": "{n} Stücke ausgelassen",
        "talk_started": "Jemand spricht über den Lautsprecher des Mähers",
        "talk_ended": "Sprechen über den Lautsprecher beendet",
        "waiting_for_sight": "Wartet, bis der Sensor hinten sieht",
        "charging_lost": "Lädt nicht",
        "charging_slow": "Lädt nur schwach (Akku kalt oder tiefentladen)",
        "kernel_fell_back": "Kernel zurückgesetzt",
        "firmware_updated": "Firmware aktualisiert",
        "firmware_failed": "Firmware-Update fehlgeschlagen",
        "alarm_settings": "Alarm-Einstellungen geändert",
        "reason_path_failed": "konnte dem Weg nicht folgen",
        "reason_approach_failed": "Anfahrt fehlgeschlagen",
        "reason_dock_failed": "kein Kontakt zur Ladestation",
        "reason_no_gps": "kein GPS-Fix",
        "stop_at_rest": "Der Mäher ruht, deshalb hat ihn der Notaus nicht gesperrt. Er kann nach Zeitplan trotzdem "
        "losfahren. Drücke STOP am Mäher, bevor du an ihm arbeitest.",
        "snooze_hour": "1 h pausieren",
        "snooze_morning": "Bis morgen früh",
    },
}


def home_reason(reason: str | None) -> str | None:
    if not reason:
        return None
    if reason == PAUSE_REASON:
        return HOME_PAUSED
    if reason.startswith("Battery"):
        return HOME_BATTERY
    if reason.startswith("Mow motor over temp"):
        return HOME_HOT
    if reason.startswith("Rain"):
        return HOME_RAIN
    return HOME_OTHER


def _number(text: str | None) -> float | None:
    match = _NUMBER.search(text or "")
    return float(match.group()) if match else None


class Texts:
    """The messages in one language, English for everything there's no translation for. MowBite OS's reasons as
    reasons.json says them, the bundled one unless given"""

    def __init__(self, language: str | None, reasons: Reasons | None = None) -> None:
        lang = (language or "en").split("-")[0].lower()
        self.lang = lang if lang in TEXTS else "en"
        self._texts = TEXTS[self.lang]
        self.reasons = reasons if reasons is not None else loaded()

    def __call__(self, key: str, **values: Any) -> str:
        return self._texts.get(key, TEXTS["en"][key]).format(**values)

    def reason(self, reason: str | None, event: dict[str, Any] | None = None) -> str:
        if not reason:
            return ""
        if (text := self.reasons.reason_text(reason, event or {}, self.lang)) is not None:
            return text
        key = f"reason_{reason}"
        if key in TEXTS["en"]:
            return self(key)
        return readable(reason)


class EventReader:
    """Reads the event stream in order, each event against the state the mower was in when it happened."""

    def __init__(self) -> None:
        self.state: str | None = None
        # the state before the current one: UNDOCKING after DOCKING is backing out for another try at the dock
        self.previous: str | None = None

    def read(self, event: dict[str, Any], texts: Texts, fallback: str | None = None) -> tuple[str, dict[str, Any]] | None:
        """fallback is robot_state's state, for the events before the first STATE event."""
        state = self.state or fallback
        if event.get("type") == "STATE":
            new = event.get("state")
            if isinstance(new, str) and new != state:
                self.previous, self.state = state, new
            elif isinstance(new, str):
                self.state = new
            # MowBite OS says why it paused. one for an emergency stop is the emergency stop's own message
            if new == "PAUSED" and isinstance(event.get("reason"), str) and event["reason"] != "EMERGENCY":
                return interpret(event, state, texts)
            return None
        if event.get("type") == "UNDOCKED" and state == "UNDOCKING" and self.previous == "DOCKING":
            return None
        return interpret(event, state, texts)


def interpret(event: dict[str, Any], state: str | None, texts: Texts) -> tuple[str, dict[str, Any]] | None:
    """The event entity's type and attributes for an OpenMower event, None when it's nothing to fire.

    state is what the mower was doing when it happened: gps is switched off on purpose outside of mowing, so losing
    it only counts while mowing.
    """
    kind = event.get("type")
    reason = event.get("reason") if isinstance(event.get("reason"), str) else None
    attempts = event.get("attempts")

    def fire(event_type: str, severity: str, message: str, **extra: Any) -> tuple[str, dict[str, Any]]:
        attrs = {"severity": severity, "message": message}
        attrs.update({k: v for k, v in extra.items() if v is not None})
        return event_type, attrs

    def told(
        event_type: str, severity: str, head: str | None = None, *, why_said: bool = True, **extra: Any
    ) -> tuple[str, dict[str, Any]]:
        """An event of MowBite OS with a fixed reason: in words as the app says it, how bad as the event says.
        why_said False: without reasons.json the head alone"""
        found = texts.reasons.describe(event, texts.lang)
        if found is not None:
            message, said = found
        else:
            # without reasons.json: the head, and the event's english message for the reason
            message, said = texts(head or event_type), None
            why = event.get("message") if isinstance(event.get("message"), str) else None
            if reason and reason != "MANUAL" and why_said:
                message = f"{message}: {why or readable(reason)}"
        own = event.get("severity")
        severity = own if own in SEVERITIES else said or severity
        fields = {k: v for k, v in event.items() if k not in ENVELOPE and isinstance(v, (str, int, float, bool))}
        return fire(event_type, severity, message, **{**fields, **extra}, reason=reason, resume=event.get("resume"))

    match kind:
        case "UNDOCKED":
            return fire("undocked", SEVERITY_INFO, texts("undocked"))
        case "AREA":
            area = event.get("area_name") or None
            message = texts("area_started", area=area) if area else texts("area_started_unnamed")
            return fire("area_started", SEVERITY_INFO, message, area_name=area)
        case "AREA_SKIPPED":
            area = event.get("area_name") if isinstance(event.get("area_name"), str) else None
            plain = texts("area_skipped")
            skipped = texts("area_skipped_named", area=area) if area else plain
            if not reason:
                return fire("area_skipped", SEVERITY_INFO, skipped, area_name=area)
            # MowBite OS says why, the area's name goes where the app's words start the same
            event_type, attributes = told("area_skipped", SEVERITY_INFO, area_name=area)
            if attributes["message"].startswith(plain):
                attributes["message"] = skipped + attributes["message"][len(plain) :]
            return event_type, attributes
        case "STATE":
            if event.get("state") == "PAUSED" and reason:
                return told("paused", SEVERITY_INFO if reason == "MANUAL" else SEVERITY_WARNING)
            return None
        case "MOWING_REFUSED":
            return told("mowing_refused", SEVERITY_WARNING)
        case "POSITION_JUMP":
            return told("position_jump", SEVERITY_WARNING)
        case "OBSTACLE_SIGHT":
            if event.get("at_start") is True and event.get("ok") is not True:
                return told("started_without_sight", SEVERITY_WARNING)
            return told("obstacle_sight", SEVERITY_INFO, "obstacle_sight_back" if event.get("ok") is True else None)
        case "ALARM":
            alarm = event.get("state")
            if alarm == "none":
                return told("alarm_cleared", SEVERITY_INFO)
            return told("alarm", SEVERITY_WARNING, alarm=alarm)
        case "CELLULAR":
            return told("cellular", SEVERITY_INFO)
        case "OBSTACLE_STATUS_MISSING":
            back = event.get("ok") is True
            return told(
                "obstacle_status_missing",
                SEVERITY_INFO if back else SEVERITY_WARNING,
                "obstacle_status_back" if back else None,
            )
        case "CELLULAR_LIMIT":
            return told("cellular_limit", SEVERITY_INFO)
        case "DOCKING_REALIGN":
            return told("docking_realign", SEVERITY_INFO)
        case "DOCK_MOVED":
            return told("dock_moved", SEVERITY_WARNING)
        case "DOCK_CONTACTS_CHECK":
            return told("dock_contacts_check", SEVERITY_WARNING)
        case "OPENMOWER_SWITCH":
            return told("openmower_switch", SEVERITY_INFO)
        case "PIECE_LEFT_OUT":
            return told("piece_left_out", SEVERITY_WARNING)
        case "PIECE_MOWED":
            return told("piece_mowed", SEVERITY_INFO)
        case "TALK_STARTED":
            return told("talk_started", SEVERITY_INFO)
        case "TALK_ENDED":
            return told("talk_ended", SEVERITY_INFO, why_said=False)
        case "WAITING_FOR_SIGHT":
            return told("waiting_for_sight", SEVERITY_WARNING)
        case "CHARGING_LOST":
            return told("charging_lost", SEVERITY_WARNING)
        case "CHARGING_SLOW":
            return told("charging_slow", SEVERITY_INFO)
        case "KERNEL_FELL_BACK":
            return told("kernel_fell_back", SEVERITY_WARNING)
        case "FIRMWARE_UPDATED":
            return told("firmware_updated", SEVERITY_INFO)
        case "FIRMWARE_FAILED":
            return told("firmware_failed", SEVERITY_ERROR)
        case "ALARM_SETTINGS":
            return told("alarm_settings", SEVERITY_INFO)
        case "DOCKING":
            why = home_reason(reason)
            value = _number(reason)
            if why == HOME_PAUSED:
                message = texts("home_paused")
            elif why == HOME_BATTERY:
                message = texts("home_battery_v", v=f"{value:.1f}") if value is not None else texts("home_battery")
            elif why == HOME_HOT:
                message = texts("home_hot_t", t=round(value)) if value is not None else texts("home_hot")
            elif why == HOME_RAIN:
                message = texts("home_rain")
            elif reason:
                message = texts("home_reason", reason=texts.reason(reason))
            else:
                message = texts("home")
            return fire(
                "heading_home",
                SEVERITY_INFO,
                message,
                reason=why,
                details=reason,
                battery_voltage=value if why == HOME_BATTERY else None,
                temperature=value if why == HOME_HOT else None,
            )
        case "DOCKED":
            return fire("docked", SEVERITY_INFO, texts("docked"))
        case "JOB_COMPLETE" | "JOB_RESET":
            event_type = kind.lower()
            said, pieces, metres = left_out(event, texts)
            return fire(event_type, SEVERITY_INFO, texts(event_type) + said, left_out_pieces=pieces, left_out=metres)
        case "FULLY_CHARGED":
            volts = event.get("battery_voltage")
            if isinstance(volts, (int, float)):
                return fire("fully_charged", SEVERITY_INFO, texts("fully_charged_v", v=f"{volts:.1f}"), battery_voltage=volts)
            return fire("fully_charged", SEVERITY_INFO, texts("fully_charged"))
        case "GPS":
            if event.get("available") or state != "MOWING":
                return None
            return fire("gps_lost", SEVERITY_WARNING, texts("gps_lost"))
        case "DOCKING_RETRY":
            why = texts.reason(reason, event)
            message = texts("docking_retry", n=attempts if attempts is not None else "", reason=why)
            return fire("docking_retry", SEVERITY_WARNING, message.replace("  ", " "), reason=reason, attempts=attempts)
        case "DOCKING_FAILED":
            why = texts.reason(reason, event)
            message = texts("docking_failed", n=attempts if attempts is not None else "?", reason=why)
            return fire("docking_failed", SEVERITY_ERROR, message, reason=reason, attempts=attempts)
        case "UNDOCKING_FAILED":
            message = (
                texts("undocking_failed_reason", reason=texts.reason(reason, event))
                if reason
                else texts("undocking_failed")
            )
            return fire("undocking_failed", SEVERITY_ERROR, message, reason=reason)
        case "NAVIGATION_ERROR":
            return fire("navigation_error", SEVERITY_ERROR, texts("navigation_error"))
        case "MOW_MOTOR_SPINUP_FAILED":
            return fire("mow_motor_spinup_failed", SEVERITY_ERROR, texts("mow_motor_spinup_failed"))
        case "EMERGENCY":
            if not event.get("emergency"):
                return fire("emergency_cleared", SEVERITY_INFO, texts("emergency_cleared"))
            message, extra = emergency_message(event.get("reason"), texts)
            return fire("emergency", SEVERITY_ERROR, message, **extra)
        case "BOOTED":
            return fire("booted", SEVERITY_INFO, texts("booted"))
        case "SHUTDOWN":
            return fire("shutdown", SEVERITY_INFO, texts("shutdown"))
    return None


def left_out(event: dict[str, Any], texts: Texts) -> tuple[str, int | None, float | None]:
    """MowBite OS: the pieces of paths a job left unmowed (JOB_COMPLETE, JOB_RESET) in words to add to its message,
    their number and their length in m. Nothing without such pieces"""
    pieces = event.get("left_out_pieces")
    if not isinstance(pieces, int) or isinstance(pieces, bool) or pieces <= 0:
        return "", None, None
    metres = finite_number(event.get("left_out"))
    said = ". " + (texts("left_out_one") if pieces == 1 else texts("left_out", n=pieces))
    if metres is not None:
        said += f" ({decimal(metres, 1, texts.lang)} m)"
    return said, pieces, metres


def emergency_message(code: Any, texts: Texts) -> tuple[str, dict[str, Any]]:
    """An emergency stop's message from the bits of its reasons (OpenMower sends their number), and the reason."""
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    elif isinstance(code, str) and code:
        return texts("emergency_code", code=code), {"reason": code}
    if not isinstance(code, int) or isinstance(code, bool) or code <= 0:
        return texts("emergency"), {}
    found = texts.reasons.describe({"type": "EMERGENCY", "emergency": True, "reason": code}, texts.lang)
    return (found[0] if found else texts("emergency_code", code=code)), {"reason": code}
