"""Constants for the Philips Avent Baby Monitor integration."""
from __future__ import annotations

import json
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
# reported by both SCD951 and SCD953/26 units — so the displayed model stays
# generic. Add an entry here only when a productId is confirmed to belong to
# exactly one model.
PRODUCT_ID_TO_MODEL: dict[str, str] = {}
DEFAULT_MODEL = "Avent Baby Monitor"

# DPS codes
DPS_NIGHT_LIGHT = "138"
DPS_BRIGHTNESS = "158"
DPS_LIGHT_COLOR = "204"
DPS_LIGHT_TIMER = "240"
DPS_LIGHT_TIMER_SWITCH = "241"
DPS_TEMPERATURE = "207"
DPS_TEMPERATURE_F = "208"
DPS_MOTION_SWITCH = "134"
DPS_MOTION_SENSITIVITY = "106"
DPS_SOUND_SWITCH = "139"
DPS_SOUND_SENSITIVITY = "140"
DPS_LULLABY_CONTROL = "201"
DPS_LULLABY_VOLUME = "209"
DPS_LULLABY_MODE = "203"
DPS_LULLABY_STATE = "246"
DPS_LULLABY_TIMER_SWITCH = "243"
DPS_LULLABY_TIMER = "244"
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
CONF_LAN_STREAMING = "lan_streaming"
DEFAULT_LAN_STREAMING = True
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
    """
    auth = f"{RTSP_USER}:{quote(password, safe='')}@" if password else ""
    return f"rtsp://{auth}{host or DEFAULT_BRIDGE_HOST}:{port}/{path or sanitize_rtsp_path(name, cam_id)}"


def redact_rtsp_url(url: str) -> str:
    """``url`` without the credentials ``build_rtsp_url`` may have put in it."""
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    authority, slash, path = rest.partition("/")
    if "@" in authority:
        authority = "***@" + authority.rsplit("@", 1)[1]
    return f"{scheme}://{authority}{slash}{path}"
