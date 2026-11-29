"""Motion and sound event payloads, per device family.

Not every monitor reports an alert the same way, which is why the binary sensors
stayed off on several models while the Philips app got the notification (issues
#40, #42, #59, #61):

- The SCD973 and SCD923 family (`kzm54lhabeeucq5a`) sets DPS 250 to
  `motion_detection` and DPS 141 to `decibel_upload`.
- The SCD951 and SCD953 family (`selj2idknqhjnids`) leaves both empty and posts
  the alarm to DPS 212 instead, as base64 JSON describing the snapshot it
  uploaded:
  `{"v":"4.0","cmd":"ipc_motion","alarm":true,"time":1783686591,"files":[...]}`
  (from the diagnostics on #61). Its noise alert uses the same shape with
  `cmd: ipc_bang` (from the diagnostics on #42).

Which of the two a monitor uses follows its firmware rather than its model: an
SCD973/26 reported every alarm in DPS 212 and left 250 and 141 empty (fork
619981b). Both paths are read on every monitor.

DPS 212 carries its own timestamp, which makes it usable on the cloud poll as
well: the value sticks around in device state, so a polled record's freshness
comes from the timestamp. A pushed record is fresh by arrival, unless the frame
carries the whole state (`pushed_alarm_record`, `alarm_fires`).

No Home Assistant imports here, so the parsing is unit-tested on its own.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging

_LOGGER = logging.getLogger(__name__)

# An event older than this is history, not something to turn a sensor on for.
# DPS 212 keeps the last alarm indefinitely, so without a cap a restart would
# replay whatever it finds. The cap has to stay above the slowest cloud poll
# (POLL_SLOW, 120s, used whenever the LAN client is connected) or a real alarm
# that lands between two polls is discarded as history, which is half of what
# kept the sensors quiet on #42. Replay protection does not rest on this number:
# `is_new_event` also requires a stamp newer than the last one acted on.
EVENT_MAX_AGE_SECONDS = 180.0

# `ipc_human` is what the SCD9xx SenseIQ family posts for a motion/human alert
# (DPS 212 cmd, confirmed on a decrypted capture 2026-09-15). Until it was listed
# here the motion sensor stayed off while the Philips app notified.
MOTION_COMMANDS = frozenset({"ipc_motion", "ipc_move", "ipc_human", "motion"})
# `ipc_bang` is what the SCD953 posts for a noise alert, confirmed by the
# diagnostics on #42. Until it was listed here the sound sensor stayed off while
# the Philips app notified. A cry is a sound alert on a baby monitor, so
# `ipc_cry` belongs here too — and the SenseIQ family names its cry alert
# `ipc_baby_cry` (confirmed in the same 2026-09-15 capture's logs).
SOUND_COMMANDS = frozenset(
    {"ipc_bang", "ipc_cry", "ipc_baby_cry", "ipc_sound", "ipc_decibel", "sound", "decibel"}
)

KNOWN_COMMANDS = MOTION_COMMANDS | SOUND_COMMANDS

# Crying specifically, a subset of the sound alerts. The SenseIQ family posts
# `ipc_baby_cry`; `ipc_cry` is the generic spelling. Kept inside SOUND_COMMANDS
# too, so a cry lights up both the generic "Sound Detected" and the dedicated
# "Crying Detected" sensor. Already part of KNOWN_COMMANDS via SOUND_COMMANDS.
CRY_COMMANDS = frozenset({"ipc_cry", "ipc_baby_cry"})

# Alarm commands already reported, so an unmapped one is logged once per run
# instead of on every poll.
_seen_unknown_commands: set[str] = set()


def decode_event_payload(raw: object) -> dict | None:
    """Decode a DPS value that carries an event as base64-encoded JSON.

    Accepts plain JSON too, since not every firmware base64s it. Returns None for
    anything unreadable: an event we cannot parse must not turn a sensor on.
    """
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None

    text = raw.strip()
    if not text.startswith("{"):
        try:
            text = base64.b64decode(text, validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            return None

    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def event_timestamp(payload: dict | None) -> float | None:
    """Seconds-since-epoch stamp of an event payload, if it has one."""
    if not payload:
        return None
    value = payload.get("time")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    # Some firmwares report milliseconds.
    if stamp > 1e11:
        stamp /= 1000.0
    return stamp if stamp > 0 else None


def alarm_event_timestamp(raw: object, commands: frozenset[str]) -> float | None:
    """Timestamp of an alarm of the given kind carried in a DPS value.

    Returns None when the payload is unreadable, is not one of `commands`, or
    says `alarm: false`.
    """
    payload = decode_event_payload(raw)
    if not payload:
        return None
    command = str(payload.get("cmd", "")).lower()
    if command not in commands:
        note_unmapped_command(command)
        return None
    if payload.get("alarm") is False:
        return None
    return event_timestamp(payload)


# A LAN frame with this many keys or more is the monitor's whole state, not a
# push of news. tinytuya can hand the answer to the query a keyed session sends
# when it comes up (`TuyaLANClient._query_baseline`) over as an ordinary push,
# and that answer holds the alarm slot, however old. Measured: an SCD973/26
# answered with all 37 keys (at 3.5, see lan_policy); the alarm pushes the lab
# replays carry DPS 212 alone. A real SCD951 push of `ipc_bang` turned the sensor
# on within a second, but its key count was not recorded. Ten sits far below the
# answer and well above a push that carries one alarm or one status. A frame at
# or above it is judged like a polled record, so a fresh record in it still fires.
FULL_STATE_MIN_KEYS = 10


def pushed_alarm_record(fresh_dps: dict | None, key: str) -> bool:
    """Whether a LAN push carries the alarm record `key` as news rather than state."""
    return bool(fresh_dps) and key in fresh_dps and len(fresh_dps) < FULL_STATE_MIN_KEYS


def pushed_decibel_event(fresh_dps: dict | None, key: str) -> bool:
    """Whether a LAN push says, in the decibel DPS `key`, that a noise was heard.

    The SCD973 and SCD923 family push `decibel_upload`, which no state frame
    carries. The SCD860 pushes "1" for each noise but also keeps "1" there as
    state (#59), so its value counts only in a push too small to be the state.
    """
    if not fresh_dps:
        return False
    value = fresh_dps.get(key)
    if value == "decibel_upload":
        return True
    return value == "1" and len(fresh_dps) < FULL_STATE_MIN_KEYS


def alarm_fires(
    timestamp: float | None,
    last_seen: float | None,
    now: float,
    pushed: bool,
    camera_id: str,
    camera_name: str,
    max_age: float = EVENT_MAX_AGE_SECONDS,
) -> bool:
    """Whether an alarm record should fire a sensor now.

    A record the LAN just pushed (`pushed_alarm_record`) is an alarm happening
    now, whatever the monitor's clock says, so it fires when it is not the
    record remembered last. The age check would drop it when that clock is off,
    without a log line. A monitor that booted without reaching Tuya is expected
    to have no time sync, which is the setup that runs on the LAN alone. A
    record found in the polled state, or in a frame carrying the whole state, is
    the slot's last alarm, which may be hours old, so it keeps the checks of
    `is_new_event`. `last_seen` is the latest stamp a sensor has seen, so a
    record from a clock that ran ahead fires once.
    """
    if timestamp is None:
        return False
    if pushed:
        if abs(now - timestamp) > max_age:
            note_clock_skew(camera_id, camera_name, now - timestamp)
        return timestamp != last_seen
    return is_new_event(timestamp, last_seen, now, max_age)


def note_clock_skew(camera_id: str, camera_name: str, seconds_behind: float) -> None:
    """Log, once per monitor per run, that a pushed alarm carried a stamp far from now."""
    if camera_id in _clock_skew_noted:
        return
    _clock_skew_noted.add(camera_id)
    _LOGGER.info(
        "An alarm pushed by %s is stamped %+.0f s from now; its clock is off "
        "(no time sync since its last boot?). Pushed alarms fire anyway",
        camera_name,
        -seconds_behind,
    )


# Monitors (by device id) whose clock skew is already logged.
_clock_skew_noted: set[str] = set()


def note_unmapped_command(command: str) -> None:
    """Log an alarm command no sensor maps to, once per command per run.

    Every family found so far names its alerts differently, and an unmapped one
    used to vanish without trace: the monitor raised an alarm, the Philips app
    notified, Home Assistant showed nothing and the log said nothing either
    (issues #42, #61). Naming it turns the next family into a one-line change
    instead of decoding a diagnostics dump by hand.
    """
    if not command or command in KNOWN_COMMANDS or command in _seen_unknown_commands:
        return
    _seen_unknown_commands.add(command)
    _LOGGER.warning(
        "Monitor reported alarm command '%s', which no motion or sound sensor maps to yet. "
        "Please report it at https://github.com/thekoma/aventproxy/issues so it can be added",
        command,
    )


def motion_event_timestamp(raw: object) -> float | None:
    """Timestamp of a motion alarm carried in a DPS value (SCD951 DPS 212)."""
    return alarm_event_timestamp(raw, MOTION_COMMANDS)


def sound_event_timestamp(raw: object) -> float | None:
    """Timestamp of a sound alarm carried in a DPS value."""
    return alarm_event_timestamp(raw, SOUND_COMMANDS)


def cry_event_timestamp(raw: object) -> float | None:
    """Timestamp of a crying alarm (``ipc_baby_cry``/``ipc_cry``) in a DPS value.

    Returns None for a non-cry sound (e.g. ``ipc_bang``) without logging it as
    unmapped, because those are still in KNOWN_COMMANDS via SOUND_COMMANDS.
    """
    return alarm_event_timestamp(raw, CRY_COMMANDS)


def alert_selection(turn_on: str, partner: str | None) -> dict[str, bool]:
    """The write that turns an alert detector on, clearing its partner if it has one.

    A monitor measured at protocol 3.5 detects motion or sound, never both, and
    acts on whichever of DPS 134 and 139 was written last without clearing the
    other, which then reads True while doing nothing (fork 04d6d28, SCD973/26).
    The partner goes first and the requested switch last, because the LAN path
    writes the values one by one in order. Turning a detector off is never
    paired: it stops detection and leaves the other as it is.
    """
    if partner is None:
        return {turn_on: True}
    return {partner: False, turn_on: True}


def poll_should_stay_fast(lan_connected: bool, has_alarm_record: bool) -> bool:
    """Whether the cloud poll must keep its short interval.

    The slow poll exists because a LAN connection normally delivers state
    changes as they happen, and for the families that report alarms in DPS 212
    that cannot be relied on. Whether 212 arrives over the LAN turns out to
    depend on the protocol version negotiated: on a session speaking 3.3 it
    never appeared, while on 3.5 an SCD951 owner saw a motion record pushed and
    the sensor fire 1.3 seconds later, against 35 seconds through the poll
    (#61, rc9). Sound on the same monitor still came through the poll.

    So the fast poll stays, as the floor rather than the mechanism: the slot
    holds only the newest alarm, so a second alert overwrites the first, and a
    monitor that falls back to 3.3 or loses its LAN session has nothing else.
    """
    if not lan_connected:
        return True
    return has_alarm_record


def is_new_event(
    timestamp: float | None,
    last_seen: float | None,
    now: float,
    max_age: float = EVENT_MAX_AGE_SECONDS,
) -> bool:
    """Whether a timestamped event should fire a sensor now.

    True only when the event is newer than the last one acted on and recent
    enough to be happening rather than remembered. A stamp from the future is
    accepted: a monitor whose clock runs ahead still reports real alarms.
    """
    if timestamp is None:
        return False
    if last_seen is not None and timestamp <= last_seen:
        return False
    return timestamp >= now - max_age

# A lullaby state that flips and flips back inside this window is not a state
# change, it is the camera re-announcing itself when a stream session ends. Real
# transitions observed on hardware stand alone; the spurious pairs measured on
# 2026-07-31 were 270 to 290 ms apart (issue #72). Two seconds is comfortably
# above that and still fast enough that a lullaby started from Home Assistant
# looks immediate.
LULLABY_SETTLE_SECONDS = 2.0


def lullaby_state_settled(
    pending: str | None,
    pending_since: float | None,
    now: float,
    settle: float = LULLABY_SETTLE_SECONDS,
) -> bool:
    """Whether a held lullaby state has stood still long enough to be believed.

    The camera emits `stopping` immediately followed by `playing` at the end of
    every viewing session, which reached the binary sensor as a flicker and could
    leave it disagreeing with the room. Holding a value briefly means such a pair
    cancels itself and never becomes entity state.
    """
    if pending is None or pending_since is None:
        return False
    return now - pending_since >= settle
