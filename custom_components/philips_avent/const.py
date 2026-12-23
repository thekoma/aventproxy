"""Constants for the Philips Avent Baby Monitor integration."""
from __future__ import annotations

import json
import math
import secrets
from urllib.parse import quote

DOMAIN = "philips_avent"

# Tuya Mobile SDK credentials (static per APK version)
# These are functional identifiers, equivalent to OAuth client_id/secret
# in other HA integrations. Same for all users of the Philips Avent app.
TUYA_SIGNING_KEY = (
    "com.philips.ph.babymonitorplus"
    "_D2:D6:95:A1:1D:1B:84:F9:25:A9:45:6E:27:F4:45:E9:FD:87:C3:74"
    ":63:AA:8A:34:32:A6:6A:23:3B:0F:D5:0F"
    "_8n459nxk9g98gqgcwrpk3csv97uuwajm"
    "_a3nfht4ufwfw9cmkspaftv4x89cx58qx"
)
TUYA_APP_KEY = "wx3at9qprkhskvkcsyhm"
TUYA_PACKAGE_NAME = "com.philips.ph.babymonitorplus"
TUYA_CH_KEY = "071d81fa"

# Default data center (Central Europe). A Tuya account is bound to one data
# center and its session id is rejected by the others, so the real host is
# resolved per account at login time by `region.py` and persisted in the config
# entry. These two constants are only the fallback for entries created before
# that resolution existed (issues #44, #58).
TUYA_API_URL = "https://a1.tuyaeu.com/api.json"
TUYA_DEFAULT_COUNTRY_CODE = "39"

# MQTT is never addressed by a constant: the login response and
# `smartlife.m.user.info.get` both return the account's own broker in their
# `domain` block (`mobileMqttsUrl`, e.g. m1.tuyaeu.com for EU accounts,
# m1.tuyaus.com for American ones) and the bridge connects to that.
TUYA_MQTT_PORT = 8883

# Device model naming (issue #42). The Tuya productId does not distinguish
# models within the SCD9xx family — the same id ("selj2idknqhjnids") has been
# reported by both SCD951 and SCD953/26 units — so an entry names the models
# the Philips app (1.9.1) lists for that productId in its string resources
# (named in the comments). The pairing is inferred from the resource names
# (bm_ecoOwl_pid next to bm_ecoOwl_deviceName); no code in the app maps one to
# the other. kzm54lhabeeucq5a is left out: the app groups it with the
# SCD951's id (bm_no1_pid "kzm54lhabeeucq5a,selj2idknqhjnids"), and its
# model screen lists SCD951/SCD953 and SCD921/SCD923 on one card. Its
# SCD921/SCD923 (thing_nightowl_pid, thing_nightOwl_deviceOne) would be wrong
# for the original SCD973 that reports it too (LULLABY_BLOCKS below), so it
# keeps the generic name.
PRODUCT_ID_TO_MODEL: dict[str, str] = {
    "selj2idknqhjnids": "Avent SCD951/SCD953",  # bm_ecoOwl_pid, bm_ecoOwl_deviceName
    "7d9t0rygsm7ztnww": "Avent SCD971/SCD973/SCD974",  # bm_no2_pid, bmp_nightowl_two_type; mty_nightowl2_pid
    "3l0hsxadkjdhijpi": "Avent SCD641/SCD643",  # mty_projectowl_pid, mty_projectowl_deviceName
}
DEFAULT_MODEL = "Avent Baby Monitor"

# DPS codes
DPS_NIGHT_LIGHT = "138"
DPS_BRIGHTNESS = "158"
DPS_LIGHT_COLOR = "204"
DPS_LIGHT_TIMER = "240"
DPS_LIGHT_TIMER_SWITCH = "241"
DPS_LIGHT_REMAINING = "242"      # light_timer_display, -1..86400: the set length while the light is on, 0 at the end
DPS_TEMPERATURE = "207"
DPS_TEMPERATURE_F = "208"
# The temperature alert, as the Philips app 1.9.1 sets it (DeviceDpUtil): one
# switch, 231, and a range whose limits it writes to 233 (upper) and 234 (lower)
# as degrees C x 10^scale, taking the scale from 233's schema for both. That
# schema is 0..4000, step 100 (examples/DPS_REFERENCE.md), so scale 2 in whole
# degrees. The app never writes 232 (temp_min_switch). On an SCD923, 231 alone
# armed both limits (01-12-2026: a "Low temperature" alarm with 232 off). The
# alarm itself is a message from Tuya's cloud, not a data point.
DPS_TEMP_ALERT = "231"           # temp_max_switch: the alert on/off, for both limits
DPS_TEMP_HIGH = "233"            # temp_max_cvalue: upper limit
DPS_TEMP_LOW = "234"             # temp_min_cvalue: lower limit, written with 233's scale
TEMP_ALERT_SCALE = 2             # 233's schema scale
DPS_MOTION_SWITCH = "134"
DPS_MOTION_SENSITIVITY = "106"
DPS_SOUND_SWITCH = "139"
DPS_SOUND_SENSITIVITY = "140"
# Both are Tuya enums "0"/"1"/"2", stored and written as strings. The Philips app
# (1.9.1) writes "0" for low, "1" for mid and "2" for high to both (its
# MotionMonitorSensitivityMode and SoundSensitivityMode); switching detection off
# is DPS 134/139, not a sensitivity value.
SENSITIVITY_VALUES = {"low": "0", "medium": "1", "high": "2"}
# The SCD860 (hduoyookoe1b3in0) has only low and high, as "0" and "1" (#59): its
# app shows two levels, and "2" is a value the monitor does not take back.
TWO_LEVEL_SENSITIVITY_VALUES = {"low": "0", "high": "1"}
TWO_LEVEL_SENSITIVITY_PRODUCTS = frozenset({"hduoyookoe1b3in0"})
DPS_LULLABY_CONTROL = "201"
DPS_LULLABY_VOLUME = "209"
DPS_LULLABY_MODE = "203"
DPS_LULLABY_STATE = "246"
DPS_LULLABY_TIMER_SWITCH = "243"
DPS_LULLABY_TIMER = "244"
DPS_LULLABY_REMAINING = "245"    # lullaby_display, -1..86400: the set length while it plays, 0 at the end
DPS_LULLABY_PLAY = "202"
DPS_LULLABY_CURRENT = "248"
# Writing "upgrade" tells the camera its recordings changed in the cloud, which
# is what the panel does after an upload or a delete. It carries no audio.
DPS_VOICE_UPGRADE = "249"
VOICE_UPGRADE_SIGNAL = "upgrade"
# Content namespace of the catalogue and of custom recordings, on every model.
LULLABY_BIZ_CODE = "phi-no-bm"
DPS_PRIVACY_MODE = "237"
DPS_POWER_STATUS = "205"
DPS_FLIP = "102"
DPS_APP_TALKING = "253"
# Alert delivery differs by firmware and by negotiated LAN protocol version. A
# decrypted capture (#51) found none of these three in the LAN DP_QUERY set, and
# on a 3.3 session none of them ever arrived as a push. From 3.4 up DPS 212 does
# arrive: an SCD951 owner measured a motion record pushed with the sensor firing
# 1.3 seconds later, where the poll took 35 (#61), and an SCD973/26 pushed motion
# and sound records within 2.4 seconds (fork 619981b). coordinator.py therefore
# pauses the cloud poll behind a 3.4+ session once the monitor has reported in
# 212, and otherwise keeps the fast poll for monitors reporting alarms in 212.
DPS_ALERT_EVENT = "250"
DPS_DECIBEL_EVENT = "141"
# Alarm record with the snapshot the camera uploaded. The SCD951 and SCD953 on
# issues #61 and #42 report alerts here instead of on DPS 250, and so did an
# SCD973/26 in the fork, with 250 and 141 empty throughout: the key follows the
# firmware, not the model, so both are read on every monitor. See events.py for
# the payload. One slot holding the newest alarm, not a queue.
DPS_ALARM_RECORD = "212"
DPS_SENSEIQ_STATUS = "3"
DPS_SLEEP_SESSION = "4"
# More SenseIQ data points, from the product schema (productId 7d9t0rygsm7ztnww)
# read out of m.life.my.group.device.list. Confirmed live on an SCD9xx.
DPS_SENSEIQ_SWITCH = "1"       # sleepiq_switch  (bool) SenseIQ on/off
DPS_AWAKE_DELAY = "8"          # awake_delay     (value, seconds) awake-alert delay
DPS_AWAKE_SWITCH = "11"        # awake_switch    (bool) baby-awake alert on/off
DPS_CRY_DET_SWITCH = "12"      # cry_det_switch  (bool) cry alert on/off
DPS_NO_SENSEIQ_SIGNAL = "15"   # no_senseiq_signal (bool) True when SenseIQ has no
                               # signal (no baby detected / "scanning crib")
DPS_DEVICE_ERRORS = "18"       # device_errors   (value) 0 = no error

# The 15 tracks, in id order, which is also the order Next steps through them.
LULLABY_CATALOGUE = (
    ("Baa Baa Black Sheep", "lullabies"),
    ("Brahms' Lullaby", "lullabies"),
    ("Rock-a-Bye Baby", "lullabies"),
    ("Golden Slumbers", "lullabies"),
    ("Hush Little Baby", "lullabies"),
    ("Mother's Shh", "noise"),
    ("Calming River", "noise"),
    ("Heartbeat", "noise"),
    ("Vacuum Cleaner", "noise"),
    ("White Noise", "noise"),
    ("Garden Bird Song", "nature_sounds"),
    ("Valley Wind", "nature_sounds"),
    ("Ocean Shore", "nature_sounds"),
    ("Night-time Nature", "nature_sounds"),
    ("Rain Shower", "nature_sounds"),
)
# Each block the catalogue is published under, as (id of the first track, step):
# track `index` has the id `first + step * index`. Units of the same product
# (kzm54lhabeeucq5a) report different blocks: the original SCD973 uses
# 3542154-3542168, a unit on firmware 1.1.12 uses 12072916-12072930 (issue #91),
# an SCD923 on firmware 1.4.0 uses 3219038-3219052 (issue #93), an SCD953P on
# firmware 2.4.1 uses 12552458-12552472 (PR #116). A unit of another product,
# 7d9t0rygsm7ztnww, on firmware 1.4.0 numbers the same catalogue backwards, from
# 18768536 for the first track down to 18768522 for the last (issue #189).
# A camera ignores DPS 202 with an id outside its own block and keeps playing.
LULLABY_BLOCKS = (
    (3542154, 1),
    (12072916, 1),
    (3219038, 1),
    (12552458, 1),
    (18768536, -1),
)
LULLABY_TRACK_MAP = {
    first + step * index: track
    for first, step in LULLABY_BLOCKS
    for index, track in enumerate(LULLABY_CATALOGUE)
}
# Next and Prev move relative to the current track, so delivering one twice
# moves two tracks. The cloud forwards a published DPS to the camera, which is
# why a step already sent over the LAN must not be mirrored there (issue #91).
LULLABY_STEP_COMMANDS = frozenset({"next", "prev"})

TIMER_OPTIONS = {
    "Off": 0,
    "5 min": 300,
    "10 min": 600,
    "20 min": 1200,
    "30 min": 1800,
    "60 min": 3600,
    "90 min": 5400,
}
TIMER_SECONDS_TO_LABEL = {v: k for k, v in TIMER_OPTIONS.items()}

LULLABY_TRACKS = [name for name, _ in LULLABY_CATALOGUE]

CONF_SID = "sid"
CONF_API_HOST = "api_host"
# Phone device id, generated once and kept, see api.new_device_id and issue #73.
CONF_DEVICE_ID = "device_id"
CONF_COUNTRY_CODE = "country_code"
CONF_ECODE = "ecode"
CONF_PARTNER = "partner_identity"
CONF_UID = "uid"
CONF_CAMERA_ID = "camera_id"
CONF_CAMERA_NAME = "camera_name"
CONF_BRIDGE_PORT = "bridge_port"
DEFAULT_BRIDGE_PORT = 38554
CONF_BRIDGE_HOST = "bridge_host"
DEFAULT_BRIDGE_HOST = "localhost"
# Two-way audio. Off by default: asking the camera for it makes the monitor stop
# a playing lullaby and restart it with a fresh timer when the stream closes
# (issue #72), so listening must not imply talking.
CONF_TALKBACK = "talkback"
DEFAULT_TALKBACK = False
# Two-way audio over the LAN: a talk on demand uses the stream's own LAN or imm
# session, as the Philips app talks, instead of a webrtc session of its own.
# Off by default (experimental). It only means something with talkback on, so
# the bridge config gets `lan_talk: true` only when both are on, and nothing
# otherwise, so a bridge config stays the same on upgrade.
CONF_LAN_TALK = "lan_talk"
DEFAULT_LAN_TALK = False
CONF_LAN_STREAMING = "lan_streaming"
DEFAULT_LAN_STREAMING = True
# Minutes between snapshots taken through the bridge while Home Assistant's own
# stream does not run. Such a snapshot starts the camera's stream when none
# runs on the bridge, which keeps it for half a minute (PR #142). 0, the
# default, takes every snapshot through the bridge, as before the option.
CONF_SNAPSHOT_INTERVAL = "snapshot_interval"
DEFAULT_SNAPSHOT_INTERVAL = 0

# Cloud fallback: what a stream uses when it does not take the LAN path.
# "webrtc", the default, is the cloud session with the STUN/TURN servers Tuya
# hands out. "webrtc_lan" keeps its media on the local network: no STUN/TURN
# servers and only the cameras' host candidates on a private address
# (signalling still goes through Tuya's cloud), so WebRTC fails when the camera
# is not on the bridge's LAN. "none" streams over the LAN only: a camera that
# cannot has no stream, there is no talkback (it rides a cloud session), and the
# bridge makes no cloud contact at all; the integration itself still uses the
# cloud API. The bridge config gets the key only when it is not the default, so
# a bridge config stays the same on upgrade.
CONF_CLOUD_FALLBACK = "cloud_fallback"
CLOUD_FALLBACK_WEBRTC = "webrtc"
CLOUD_FALLBACK_WEBRTC_LAN = "webrtc_lan"
CLOUD_FALLBACK_NONE = "none"
CLOUD_FALLBACK_OPTIONS = [CLOUD_FALLBACK_WEBRTC, CLOUD_FALLBACK_WEBRTC_LAN, CLOUD_FALLBACK_NONE]
DEFAULT_CLOUD_FALLBACK = CLOUD_FALLBACK_WEBRTC


def talkback_enabled(options) -> bool:
    """Whether two-way audio is on: it rides a cloud session, which the cloud fallback none leaves out."""
    return bool(options.get(CONF_TALKBACK, DEFAULT_TALKBACK)) and (
        options.get(CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK) != CLOUD_FALLBACK_NONE
    )


def options_error(options) -> str | None:
    """The options form's error for these options, or None.

    The cloud fallback none streams over the LAN only, which needs LAN
    streaming: with LAN streaming off as well, no camera could stream. It has
    no talkback either, which rides a cloud session, so the form refuses it
    with talkback on rather than turn talkback off behind the user's back.
    """
    if options.get(CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK) != CLOUD_FALLBACK_NONE:
        return None
    if not options.get(CONF_LAN_STREAMING, DEFAULT_LAN_STREAMING):
        return "no_cloud_needs_lan"
    if options.get(CONF_TALKBACK, DEFAULT_TALKBACK):
        return "no_cloud_no_talkback"
    return None


# "Password on the RTSP streams": off by default, as the bridge has always
# been (it listens on localhost only unless told otherwise). On, the bridge
# asks every RTSP client for the password (Digest, user RTSP_USER), the
# camera's stream URL carries it, and the bridge's /status asks for the status
# token. The options flow makes both secrets once when the option is turned
# on and keeps them in the entry's options while it stays on.
CONF_RTSP_AUTH = "rtsp_auth"
DEFAULT_RTSP_AUTH = False
CONF_BRIDGE_RTSP_PASSWORD = "bridge_rtsp_password"
CONF_BRIDGE_STATUS_TOKEN = "bridge_status_token"
RTSP_USER = "homeassistant"


def rtsp_auth_options(options: dict, previous: dict) -> dict:
    """``options`` with the bridge's RTSP password and status token, while the option is on.

    The secrets already in ``previous`` are kept, so a stream URL stays the
    same across options changes; turning the option off drops them.
    """
    out = {k: v for k, v in options.items() if k not in (CONF_BRIDGE_RTSP_PASSWORD, CONF_BRIDGE_STATUS_TOKEN)}
    if out.get(CONF_RTSP_AUTH, DEFAULT_RTSP_AUTH):
        for key in (CONF_BRIDGE_RTSP_PASSWORD, CONF_BRIDGE_STATUS_TOKEN):
            out[key] = previous.get(key) or secrets.token_urlsafe(32)
    return out


def active_rtsp_password(options: dict) -> str | None:
    """The RTSP password in use: the entry's, while the option is on."""
    if not options.get(CONF_RTSP_AUTH, DEFAULT_RTSP_AUTH):
        return None
    return options.get(CONF_BRIDGE_RTSP_PASSWORD) or None


def active_status_token(options: dict) -> str | None:
    """The token for the bridge's /status, while the option is on."""
    if not options.get(CONF_RTSP_AUTH, DEFAULT_RTSP_AUTH):
        return None
    return options.get(CONF_BRIDGE_STATUS_TOKEN) or None


# The camera's stream URL asks the bridge for an AAC copy of the G.711 audio
# (?audio=aac, see build_rtsp_url), because Home Assistant's HLS keeps only AAC
# and MP3 and plays the cameras without sound. Costs one ffmpeg per stream
# while Home Assistant plays it; other clients of the bridge are not affected.
# A bridge before 2026.12.0 ignores the query.
CONF_AAC_AUDIO = "aac_audio"
DEFAULT_AAC_AUDIO = False


def sensitivity_values(product_id: str | None) -> dict[str, str]:
    """The sensitivity options a product has, each with the DPS value it writes."""
    if product_id in TWO_LEVEL_SENSITIVITY_PRODUCTS:
        return TWO_LEVEL_SENSITIVITY_VALUES
    return SENSITIVITY_VALUES


def sensitivity_option(value, values: dict[str, str] = SENSITIVITY_VALUES) -> str | None:
    """The select option for a sensitivity DPS value ("0"/"1"/"2", also as int), or None."""
    for option, raw in values.items():
        if str(value) == raw:
            return option
    return None


def temp_alert_celsius(value) -> float | None:
    """A temperature alert limit (degrees C x 10^scale) in degrees C, or None."""
    try:
        return int(value) / 10**TEMP_ALERT_SCALE
    except (TypeError, ValueError):
        return None


def temp_alert_raw(celsius: float) -> int:
    """Degrees C as the app writes a limit, x 10^scale, for 233 and 234 alike,
    rounded first to a whole degree (half up), the schema's step. The entity's
    step of 1 is only a hint to the frontend; a service call or a Fahrenheit
    display can still pass 22.5 or 26.667."""
    return math.floor(celsius + 0.5) * 10**TEMP_ALERT_SCALE


def lullaby_report_id(raw: object) -> int | None:
    """The track id in a DPS 248 report, or None when there is none.

    Most units report the record as JSON. The SCD953P on firmware 2.4.1 escapes
    its quotes (`{\\"id\\":12552458}`), which is not valid JSON until they are
    unescaped, and a record encoded twice decodes to a string first (PR #116).
    """
    report = raw
    if isinstance(report, str):
        try:
            report = json.loads(report)
        except ValueError:
            try:
                report = json.loads(report.replace('\\"', '"'))
            except ValueError:
                return None
    if isinstance(report, str):
        try:
            report = json.loads(report)
        except ValueError:
            return None
    if not isinstance(report, dict):
        return None
    track_id = report.get("id")
    # bool is an int subclass, and a float id never matches a block.
    return track_id if type(track_id) is int else None


def lullaby_track_id(name: str, current_id: int | None) -> int | None:
    """The id to send in DPS 202 to play `name` on this camera.

    The block is taken from the id the camera last reported in DPS 248, since
    that is the only sign of which catalogue it holds. With nothing reported
    yet, the original block is assumed, which is what every release before
    issue #91 sent.
    """
    if name not in LULLABY_TRACKS:
        return None
    first, step = LULLABY_BLOCKS[0]
    if isinstance(current_id, int):
        for block_first, block_step in LULLABY_BLOCKS:
            if 0 <= (current_id - block_first) * block_step < len(LULLABY_CATALOGUE):
                first, step = block_first, block_step
                break
    return first + step * LULLABY_TRACKS.index(name)


def mirror_dps_to_cloud(dps: dict) -> bool:
    """Whether a command the LAN already delivered should also go to the cloud.

    The mirror keeps the cloud state in step, which is harmless for values and
    for play, pause and stop. A relative step is not idempotent, and the cloud
    forwards it to the camera, so Next would advance two tracks (issue #91).
    """
    return dps.get(DPS_LULLABY_CONTROL) not in LULLABY_STEP_COMMANDS


def seconds_left(value) -> int | None:
    """A timer's time left in seconds; 0 when it is not running (-1), None when unknown."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return max(seconds, 0)


class Countdown:
    """Counts a lullaby or night light timer down between the monitor's reports.

    The monitor does not count DPS 245 or 242 down: while the lullaby plays
    (245) or the light is on (242) it holds the length the timer was set to,
    and it reads 0 when the timer ends. Measured with 5-minute timers: 245 on
    an SCD923 over the cloud (21-11-2026), 245 and 242 on an SCD923 and an
    SCD951 over the LAN (01-12-2026; the light went off at 5:00 and 242 read
    0 before and after the run, but still 300 just after the light was
    switched off by hand). A new length while the lullaby plays restarts
    the monitor's timer at that moment, and so does the light going on again
    after it was switched off (SCD951, 01-12-2026). While nothing plays 245
    reads either 0 or the set length (21-11-2026: 300 or 0 on an SCD923,
    5400 or 0 on an SCD951; 01-12-2026: 1800 on an SCD923 before a run,
    300 after a stop on both), and with the light off 242 read 1800 once
    from the cloud (02-11-2026). So the length alone cannot tell a run from
    a held value; `running` (the lullaby playing, DPS 246; the light on, DPS
    138) can.

    The end is the moment a run starts, or a new length is seen while it
    runs, plus that length; the same length reported again keeps the end,
    and a stop clears it. A pause (`paused`, lullaby_paused) keeps the end:
    the monitor's own timer runs on through a pause, so a resume ends at the
    original time (01-12-2026, 5-minute timer: an SCD951 paused from Home
    Assistant for 30 or 60 s and resumed ended 5:00 after the first play; an
    SCD923 that played again by itself 19 s after a pause from Home
    Assistant ended 5:00 to 5:07 after the first play). Anything else that
    stops the lullaby clears the end at once, and the next play is a new
    run: a stop and a play start a full run again (both models), and a talk
    from the Philips app, which interrupts the lullaby until it plays again
    by itself, restarts the monitor's timer at that resume (SCD923,
    01-12-2026: a 45 s talk, the run ended 5:00 after the resume). A pause
    that lasts past the end clears it at the next report (245 read 0 at 5:00
    while an SCD951 stood paused), and a play after it starts a new run.
    After a restart the end comes back from the saved state, as long as the
    length is still the same and the end has not passed. Times are seconds
    since the epoch.

    Without `running` (None: 246 or 138 not reported) only the length counts,
    as a fallback: a monitor that never reports them still gets a countdown
    from the first report of a length. The cost is that a held length then
    counts down while nothing runs, and a start with the length of the run
    before it keeps that run's end (it showed 0 for a whole lullaby on
    02-11-2026).
    """

    def __init__(self, length: int | None = None, ends_at: float | None = None):
        self.length = length
        self.ends_at = ends_at
        self.paused = False

    @classmethod
    def restored(cls, saved: dict, now: float) -> Countdown:
        """The countdown saved before a restart (length and ends_at).

        An end that passed while Home Assistant was down belongs to a run that
        is over, so a new run of the same length counts anew.
        """
        length, ends_at = saved.get("length"), saved.get("ends_at")
        if not isinstance(length, int) or not isinstance(ends_at, (int, float)):
            return cls()
        return cls(length, float(ends_at) if ends_at > now else None)

    def seen(self, value, now: float, running: bool | None = None, paused: bool = False) -> None:
        length = seconds_left(value)
        if length is None:
            length = self.length
        if length is None:
            return
        if running is False and paused and self.ends_at is not None and self.ends_at > now and length:
            self.paused = True                        # the monitor's timer runs on
            return
        if self.paused and self.ends_at is not None and self.ends_at <= now:
            self.ends_at = None                       # the run ended during the pause
        self.paused = False
        if length == 0 or running is False:
            self.length, self.ends_at = length, None
        elif length != self.length or self.ends_at is None:
            self.length, self.ends_at = length, now + length

    def left(self, now: float) -> int | None:
        """Whole seconds left, rounded up; 0 when not running, None before any report."""
        if self.length is None:
            return None
        if self.ends_at is None:
            return 0
        return max(0, math.ceil(self.ends_at - now))


def lullaby_running(dps: dict | None) -> bool | None:
    """Whether the lullaby plays on its timer (DPS 246, 243), for its Countdown.

    None only when 246 is not reported (Countdown then counts from the length
    alone). Any state but "playing" means nothing plays: 246 reads "stopping"
    after a pause as after a stop (lullaby_paused tells them apart). A
    lullaby whose timer is switched off plays until it is stopped, while 245
    may still hold the length (300 on an SCD951, 01-12-2026): no countdown
    then.
    """
    if (dps or {}).get(DPS_LULLABY_TIMER_SWITCH) is False:
        return False
    state = (dps or {}).get(DPS_LULLABY_STATE)
    if state == "playing":
        return True
    if state is None:
        return None
    return False


def lullaby_paused(dps: dict | None) -> bool:
    """Whether a lullaby that does not play stands paused (DPS 201 "pause"), for its Countdown.

    246 reads "stopping" after a pause and after a stop alike; 201 tells a
    pause from Home Assistant apart (01-12-2026): "pause" on both models (an
    SCD951 stays paused; an SCD923 played again by itself 22 s later, with
    201 "pause" until then), and the end is kept. Anything else is no pause
    and clears the end: "stop" after a stop from Home Assistant (both
    models), and "play" after a stop from the Philips app or the parent unit
    (both models), during a talk from the app (SCD923: the monitor's timer
    restarted when the lullaby came back), and when a timer ran out (245
    then reads 0). A pause from the app or the parent unit was not measured.
    Over the cloud 201 read "play" in every 30 s poll (both models,
    01-12-2026; no poll caught a pause), so a pause seen there counts as a
    stop.
    Without 201 a "stopping" counts as a stop, as before.
    """
    dps = dps or {}
    return dps.get(DPS_LULLABY_CONTROL) == "pause" and dps.get(DPS_LULLABY_TIMER_SWITCH) is not False


def night_light_running(dps: dict | None) -> bool | None:
    """Whether the night light is on on its timer (DPS 138, 241), for its Countdown.

    None when 138 is not reported (Countdown then counts from the length
    alone). With its timer switched off the light stays on, while 242 may
    still hold the length: no countdown then.
    """
    if (dps or {}).get(DPS_LIGHT_TIMER_SWITCH) is False:
        return False
    on = (dps or {}).get(DPS_NIGHT_LIGHT)
    return on if isinstance(on, bool) else None


def sanitize_rtsp_path(name: str, cam_id: str) -> str:
    """Convert a camera display name into an RTSP path component.

    Spaces, forward slashes and backslashes are replaced with underscores.
    If the result is empty or consists only of an underscore, falls back to
    the camera id. Returns the path component WITHOUT a leading slash; the
    caller composes the URL.

    Mirrors `pkg/storage/path.go::SanitizeRTSPPath` in the Go bridge. The two
    helpers MUST stay in sync — they determine whether the integration's RTSP
    URL matches the path the bridge serves.
    """
    safe = name.replace(" ", "_").replace("/", "_").replace("\\", "_")
    if safe == "" or safe == "_":
        safe = cam_id
    return safe


def rtsp_paths(cameras: list[tuple[str, str]]) -> dict[str, str]:
    """The RTSP path the bridge serves for each camera, as {camera id: path}.

    cameras: (camera id, camera name) in the order of the bridge config. Two
    cameras with the same name (both left as "Philips Avent Baby Monitor")
    sanitize to the same path; the bridge then serves the later one under
    `<path>_<first 6 characters of its id>`, and `_<n>` on top if that is
    taken too, skipping a camera without an id and a repeated id. Mirrors `cmd/addon/addon.go`
    (assignPaths); without it both entities pulled the first camera's stream.
    """
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    paths: dict[str, str] = {}
    for cam_id, name in cameras:
        if not cam_id or cam_id in seen_ids:
            continue
        seen_ids.add(cam_id)
        base = sanitize_rtsp_path(name, cam_id)
        path = base
        if path in seen_paths:
            suffix = cam_id[:6]
            path = f"{base}_{suffix}"
            n = 2
            while path in seen_paths:
                path = f"{base}_{suffix}_{n}"
                n += 1
        seen_paths.add(path)
        paths[cam_id] = path
    return paths


def unique_camera_name(name: str, cam_id: str, path: str) -> str:
    """The camera's name, told apart the way the bridge tells its path apart.

    A camera that shares its path (its name after sanitizing) with another
    gets the bridge's path suffix, with spaces for underscores ("Philips Avent
    Baby Monitor" served as ".../Philips_Avent_Baby_Monitor_f6e5d4" becomes
    "Philips Avent Baby Monitor f6e5d4"), so the device, its entities and its
    stream carry the same mark. Any other camera keeps its name unchanged.
    """
    base = sanitize_rtsp_path(name, cam_id)
    if path == base or not path.startswith(base + "_"):
        return name
    return f"{name} {path[len(base) + 1:].replace('_', ' ')}"


def build_rtsp_url(
    host: str,
    port: int,
    name: str,
    cam_id: str,
    path: str | None = None,
    *,
    password: str | None = None,
    aac_audio: bool = False,
) -> str:
    """Build the RTSP URL Home Assistant should pull the stream from.

    The host defaults to localhost, which only holds when the bridge runs
    alongside Home Assistant (add-on, or same container). A bridge in its own
    container or on another machine is not reachable there, and the resulting
    "Connection refused" makes the camera entity flap between Unavailable and
    Idle, because Home Assistant marks a camera unavailable while its stream
    cannot be opened (issue #62).

    ``password`` puts the bridge's RTSP credentials in the URL. Such a URL is a
    secret: log ``redact_rtsp_url`` of it instead.

    ``aac_audio`` asks the bridge for the AAC copy of the audio on this
    connection (``?audio=aac``); an older bridge ignores the query.
    """
    auth = f"{RTSP_USER}:{quote(password, safe='')}@" if password else ""
    query = "?audio=aac" if aac_audio else ""
    return f"rtsp://{auth}{host or DEFAULT_BRIDGE_HOST}:{port}/{path or sanitize_rtsp_path(name, cam_id)}{query}"


def redact_rtsp_url(url: str) -> str:
    """``url`` without the credentials ``build_rtsp_url`` may have put in it."""
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    authority, slash, path = rest.partition("/")
    if "@" in authority:
        authority = "***@" + authority.rsplit("@", 1)[1]
    return f"{scheme}://{authority}{slash}{path}"
