"""Sensor entities for Philips Avent Baby Monitor."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import aiohttp
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed

from . import senseiq
from .bridge_status import (
    STATUS_POLL_SECONDS,
    STATUS_TIMEOUT,
    STREAM_PATH_UNIQUE_ID_SUFFIX,
    STREAM_PATHS,
    parse_status,
    status_url,
)
from .const import (
    CONF_BRIDGE_HOST,
    CONF_BRIDGE_PORT,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DOMAIN,
    DPS_DEVICE_ERRORS,
    DPS_LIGHT_REMAINING,
    DPS_LIGHT_TIMER_SWITCH,
    DPS_LULLABY_REMAINING,
    DPS_LULLABY_TIMER_SWITCH,
    DPS_SENSEIQ_STATUS,
    DPS_SLEEP_SESSION,
    DPS_TEMPERATURE,
    Countdown,
    lullaby_paused,
    active_status_token,
    lullaby_running,
    night_light_running,
)
from .coordinator import PhilipsAventCoordinator
from .entity import add_entities_when_ready, build_device_info, dps_present

_LOGGER = logging.getLogger(__name__)

SLEEP_STAGE_OPTIONS = list(senseiq.SLEEP_STAGES)
STREAM_PATH_OPTIONS = list(STREAM_PATHS)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    entities = []

    status = BridgeStatusCoordinator(
        hass,
        data["session"],
        status_url(
            # An empty host is localhost, as build_rtsp_url makes it for the camera.
            entry.options.get(CONF_BRIDGE_HOST) or DEFAULT_BRIDGE_HOST,
            entry.options.get(CONF_BRIDGE_PORT, DEFAULT_BRIDGE_PORT),
        ),
        token=active_status_token(entry.options),
    )
    for cam_id, coordinator in data["coordinators"].items():
        entities.append(AventTemperatureSensor(coordinator, cam_id))
        entities.append(AventStreamPathSensor(status, coordinator, cam_id))
        entities.append(AventWifiSignalSensor(coordinator, cam_id))
        add_entities_when_ready(
            coordinator, async_add_entities, _senseiq_sensors(coordinator, cam_id), entry.async_on_unload
        )
        add_entities_when_ready(coordinator, async_add_entities, [
            # Either data point will do: the time left may be missing from
            # what the monitor has reported so far, the timer's switch is
            # always reported.
            (_any_present(DPS_LULLABY_REMAINING, DPS_LULLABY_TIMER_SWITCH), partial(_time_left, coordinator, cam_id, DPS_LULLABY_REMAINING, "lullaby_time_left", "mdi:timer-music-outline", lullaby_running, lullaby_paused)),
            (_any_present(DPS_LIGHT_REMAINING, DPS_LIGHT_TIMER_SWITCH), partial(_time_left, coordinator, cam_id, DPS_LIGHT_REMAINING, "night_light_time_left", "mdi:timer-outline", night_light_running)),
        ], entry.async_on_unload)

    async_add_entities(entities)


def _senseiq_sensors(coordinator: PhilipsAventCoordinator, cam_id: str) -> list:
    """SenseIQ sensors, grouped by the data point each group needs.

    Only monitors that actually expose a data point get its sensors. DPS 4 may
    hold a persisted, completed session, so its group depends on the session
    being decodable rather than active.
    """

    def night_summary() -> list:
        # Nightly sleep summary from the SenseIQ cloud aggregate. Accurate,
        # full-night figures (unlike DPS 4, which resets mid-night). The values
        # fill in on the first cloud fetch.
        return [
            AventNightSleepSensor(coordinator, cam_id),
            AventNightDurationSensor(coordinator, cam_id, "night_in_bed", "in_bed_seconds", "mdi:bed"),
            AventNightDurationSensor(coordinator, cam_id, "night_deep_sleep", "deep_seconds", "mdi:sleep"),
            AventNightDurationSensor(coordinator, cam_id, "night_light_sleep", "light_seconds", "mdi:power-sleep"),
            AventNightDurationSensor(coordinator, cam_id, "night_awake", "awake_seconds", "mdi:sleep-off"),
        ]

    return [
        (
            lambda dps: senseiq.decode_status(dps.get(DPS_SENSEIQ_STATUS)) is not None,
            lambda: [AventBreathingSensor(coordinator, cam_id), AventSenseIQStateSensor(coordinator, cam_id)],
        ),
        (
            lambda dps: senseiq.decode_sleep_session(dps.get(DPS_SLEEP_SESSION)) is not None,
            lambda: [
                AventSleepStartSensor(coordinator, cam_id),
                AventSleepDurationSensor(coordinator, cam_id),
                AventSleepStageSensor(coordinator, cam_id),
            ],
        ),
        (dps_present(DPS_DEVICE_ERRORS), lambda: [AventDeviceErrorsSensor(coordinator, cam_id)]),
        (dps_present(DPS_SENSEIQ_STATUS), night_summary),
    ]


class AventTemperatureSensor(CoordinatorEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_has_entity_name = True
    _attr_translation_key = "temperature"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_temperature"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def native_value(self) -> float | None:
        dps = self.coordinator.data
        if dps and DPS_TEMPERATURE in dps:
            return dps[DPS_TEMPERATURE] / 100.0
        return None


class AventWifiSignalSensor(CoordinatorEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_has_entity_name = True
    _attr_translation_key = "wifi_signal"
    _attr_icon = "mdi:wifi"
    _attr_entity_registry_enabled_default = True

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_wifi_signal"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def native_value(self) -> int | None:
        if hasattr(self.coordinator, "rssi"):
            return self.coordinator.rssi
        return None


class _SenseIQEntity(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str, key: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_{key}"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    def _status(self) -> dict | None:
        # A stale status would keep showing the last breathing rate after the
        # baby has gone, so it reads as unknown instead (issue #74).
        if self.coordinator.senseiq_status_stale:
            return None
        return senseiq.decode_status(
            (self.coordinator.data or {}).get(DPS_SENSEIQ_STATUS)
        )

    def _session(self) -> dict | None:
        return senseiq.decode_sleep_session(
            (self.coordinator.data or {}).get(DPS_SLEEP_SESSION)
        )

    def _session_active(self, session: dict | None) -> bool:
        """Whether DPS 4 is a running session, kept up while the baby stays in bed."""
        return senseiq.is_session_active(
            session, in_bed_since=self.coordinator.baby_in_bed_since
        )


class AventBreathingSensor(_SenseIQEntity):
    """Live breathing rate from DPS 3."""

    _attr_translation_key = "breathing_rate"
    _attr_native_unit_of_measurement = "breaths/min"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:lungs"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator, cam_id, "breathing_rate")

    @property
    def native_value(self) -> int | None:
        status = self._status()
        return status["breaths_per_minute"] if status else None

    @property
    def extra_state_attributes(self) -> dict | None:
        status = self._status()
        if not status:
            return None
        return {"state": status.get("state")}


class AventSenseIQStateSensor(_SenseIQEntity):
    """Raw SenseIQ presence/state flag from DPS 3 until its vocabulary is known."""

    _attr_translation_key = "senseiq_state"
    _attr_icon = "mdi:baby-face-outline"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator, cam_id, "senseiq_state")

    @property
    def native_value(self) -> str | None:
        status = self._status()
        if not status:
            return None
        value = status.get("state")
        return str(value) if value is not None else None

    @property
    def extra_state_attributes(self) -> dict:
        session = self._session()
        end = senseiq.session_end_timestamp(session)

        attrs = {
            "session_active": self._session_active(session),
        }

        if session:
            attrs["last_session_start"] = session.get("start")
            attrs["last_session_duration_seconds"] = session.get("duration_seconds")
            attrs["last_session_end"] = end
            attrs["last_recorded_stage"] = session.get("current_stage")

        return attrs


class AventSleepStartSensor(_SenseIQEntity):
    """Start of the CURRENT SenseIQ session."""

    _attr_translation_key = "sleeping_since"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:bed-clock"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator, cam_id, "sleeping_since")

    @property
    def native_value(self) -> datetime | None:
        session = self._session()
        if not session or not self._session_active(session):
            return None

        start = session.get("start")
        if start is None:
            return None

        return datetime.fromtimestamp(start, tz=UTC)

    @property
    def extra_state_attributes(self) -> dict:
        session = self._session()
        return {"session_active": self._session_active(session)}


class AventSleepDurationSensor(_SenseIQEntity):
    """Duration of the CURRENT SenseIQ session."""

    _attr_translation_key = "sleep_duration"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:sleep"
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator, cam_id, "sleep_duration")

    @property
    def native_value(self) -> int | None:
        session = self._session()
        if not session or not self._session_active(session):
            return None
        return session.get("duration_seconds")

    @property
    def extra_state_attributes(self) -> dict | None:
        session = self._session()
        if not session:
            return None

        active = self._session_active(session)
        totals = session.get("totals_seconds") or {}

        return {
            "session_active": active,
            "last_session_end": senseiq.session_end_timestamp(session),
            "awake_seconds": totals.get("awake"),
            "light_sleep_seconds": totals.get("light"),
            "deep_sleep_seconds": totals.get("deep"),
            "stages": session.get("stages"),
        }


class AventSleepStageSensor(_SenseIQEntity):
    """Current stage only while DPS 4 is a live session."""

    _attr_translation_key = "sleep_stage"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SLEEP_STAGE_OPTIONS
    _attr_icon = "mdi:power-sleep"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator, cam_id, "sleep_stage")

    @property
    def native_value(self) -> str | None:
        session = self._session()
        if not session or not self._session_active(session):
            return None
        return session.get("current_stage")

    @property
    def extra_state_attributes(self) -> dict | None:
        session = self._session()
        if not session:
            return None

        active = self._session_active(session)
        return {
            "session_active": active,
            "current_stage_seconds": (
                session.get("current_stage_seconds") if active else None
            ),
            "last_session_end": senseiq.session_end_timestamp(session),
        }


class AventDeviceErrorsSensor(CoordinatorEntity, SensorEntity):
    """Device error code from DPS 18 (``device_errors``): 0 means no error."""

    _attr_has_entity_name = True
    _attr_translation_key = "device_errors"
    _attr_icon = "mdi:alert-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_device_errors"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def native_value(self) -> int | None:
        dps = self.coordinator.data
        if not dps or DPS_DEVICE_ERRORS not in dps:
            return None
        try:
            return int(dps[DPS_DEVICE_ERRORS])
        except (TypeError, ValueError):
            return None


def _fmt_duration(seconds: int | None) -> str | None:
    """Human-readable "H h MM min" (or "M min" under an hour)."""
    if seconds is None:
        return None
    minutes = int(seconds) // 60
    hours, mins = divmod(minutes, 60)
    return f"{hours} h {mins:02d} min" if hours else f"{mins} min"


class AventNightDurationSensor(CoordinatorEntity, SensorEntity):
    """A single duration field of the SenseIQ nightly sleep summary.

    Reported in minutes (graphable/recordable). A readable "H h MM min" string
    and the raw seconds are on the attributes.
    """

    # No DURATION device_class on purpose: it makes Home Assistant convert the
    # value to a per-entity display unit (which stuck to seconds), fighting the
    # readable minutes. A plain minutes measurement shows "633 min" directly, and
    # the readable "H h MM min" string is on the `formatted` attribute.
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: PhilipsAventCoordinator, cam_id: str,
        key: str, field: str, icon: str,
    ):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._field = field
        self._attr_translation_key = key
        self._attr_icon = icon
        self._attr_unique_id = f"{cam_id}_{key}"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    def _seconds(self) -> int | None:
        day = getattr(self.coordinator, "sleep_day", None)
        return day.get(self._field) if day else None

    @property
    def native_value(self) -> int | None:
        secs = self._seconds()
        return round(secs / 60) if secs is not None else None

    @property
    def extra_state_attributes(self) -> dict | None:
        secs = self._seconds()
        if secs is None:
            return None
        return {"formatted": _fmt_duration(secs), "seconds": secs}


class AventNightSleepSensor(AventNightDurationSensor):
    """Headline nightly sleep (light + deep), with the full breakdown as attrs."""

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(
            coordinator, cam_id, "night_sleep", "asleep_seconds", "mdi:weather-night"
        )

    @property
    def extra_state_attributes(self) -> dict | None:
        day = getattr(self.coordinator, "sleep_day", None)
        if not day:
            return None

        def _dt(ep):
            return datetime.fromtimestamp(ep, tz=UTC) if ep else None

        return {
            "date": day.get("date"),
            # Readable strings (used by the morning-summary notification).
            "formatted": _fmt_duration(day.get("asleep_seconds")),
            "in_bed": _fmt_duration(day.get("in_bed_seconds")),
            "deep_sleep": _fmt_duration(day.get("deep_seconds")),
            "light_sleep": _fmt_duration(day.get("light_seconds")),
            "awake": _fmt_duration(day.get("awake_seconds")),
            "no_signal": _fmt_duration(day.get("no_signal_seconds")),
            # Raw seconds (for automations / templates).
            "in_bed_seconds": day.get("in_bed_seconds"),
            "deep_sleep_seconds": day.get("deep_seconds"),
            "light_sleep_seconds": day.get("light_seconds"),
            "awake_seconds": day.get("awake_seconds"),
            "no_signal_seconds": day.get("no_signal_seconds"),
            "in_bed_from": _dt(day.get("start")),
            "in_bed_to": _dt(day.get("end")),
            "session_count": day.get("session_count"),
        }


def _any_present(*dps_ids: str):
    """A readiness check for add_entities_when_ready: one of the data points exists."""
    return lambda dps: any(dps_id in dps for dps_id in dps_ids)


def _time_left(coordinator: PhilipsAventCoordinator, cam_id: str, dps_id: str, key: str, icon: str, running, paused=None) -> list:
    return [AventTimeLeftSensor(coordinator, cam_id, dps_id, key, icon, running, paused)]


COUNTDOWN_TICK = timedelta(seconds=30)


class _CountdownData(ExtraStoredData):
    """A countdown's length and end, kept across restarts."""

    def __init__(self, length: int | None, ends_at: float | None):
        self.length = length
        self.ends_at = ends_at

    def as_dict(self) -> dict[str, Any]:
        return {"length": self.length, "ends_at": self.ends_at}


class AventTimeLeftSensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Time left on the lullaby or night light timer; 0 while it is not running.

    Counted down here (const.Countdown): the monitor reports only the length
    the timer was set to, and 0 when it ends. The state moves every 30 s while
    a timer runs; `ends_at` says when it will end.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str, dps_id: str, key: str, icon: str, running, paused=None):
        super().__init__(coordinator)
        self._dps_id = dps_id
        # Whether the lullaby plays or the light is on (const.lullaby_running,
        # const.night_light_running): a run starts and ends the countdown.
        self._running = running
        # Whether it stands paused (const.lullaby_paused): a pause keeps the end.
        self._paused = paused or (lambda dps: False)
        self._attr_translation_key = key
        self._attr_icon = icon
        self._attr_unique_id = f"{cam_id}_{key}"
        self._attr_device_info = build_device_info(coordinator, cam_id)
        self._countdown = Countdown()

    def _raw(self):
        return (self.coordinator.data or {}).get(self._dps_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_extra_data()
        if last is not None:
            self._countdown = Countdown.restored(last.as_dict(), time.time())
        self._countdown.seen(self._raw(), time.time(), self._running(self.coordinator.data), self._paused(self.coordinator.data))
        self.async_on_remove(async_track_time_interval(self.hass, self._tick, COUNTDOWN_TICK))

    @callback
    def _tick(self, _now) -> None:
        if self._countdown.ends_at is not None:
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._countdown.seen(self._raw(), time.time(), self._running(self.coordinator.data), self._paused(self.coordinator.data))
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> int | None:
        return self._countdown.left(time.time())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        ends_at = self._countdown.ends_at
        return {"ends_at": datetime.fromtimestamp(ends_at, UTC).isoformat()} if ends_at else None

    @property
    def extra_restore_state_data(self) -> _CountdownData:
        return _CountdownData(self._countdown.length, self._countdown.ends_at)
class BridgeStatusCoordinator(DataUpdateCoordinator):
    """Polls the bridge's /status (bridge_status.py) for the Stream path sensors.

    One per entry. It polls only while a Stream path sensor is enabled (they
    are off by default), and a bridge that does not answer (an older one, or
    one restarting) makes only those sensors unavailable.
    """

    def __init__(
        self, hass: HomeAssistant, session: aiohttp.ClientSession, url: str, *, token: str | None = None
    ) -> None:
        super().__init__(
            hass, _LOGGER, name="Philips Avent bridge status", update_interval=timedelta(seconds=STATUS_POLL_SECONDS)
        )
        self._session = session
        self._url = url
        # The bridge's /status asks for it while the RTSP streams have a password.
        self._headers = {"Authorization": f"Bearer {token}"} if token else None

    async def _async_update_data(self) -> dict[str, dict]:
        try:
            async with asyncio.timeout(STATUS_TIMEOUT):
                async with self._session.get(self._url, headers=self._headers) as response:
                    response.raise_for_status()
                    document = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(f"bridge status at {self._url} unreachable: {err}") from err
        return parse_status(document)


class AventStreamPathSensor(CoordinatorEntity, SensorEntity):
    """The path the bridge streams this camera over now: local, imm, WebRTC or idle.

    From the bridge's /status, polled every 30 s while the sensor is enabled.
    The attributes say since when, and the last time the bridge left the LAN
    path (or did not try it) and why. Unavailable while the bridge does not
    answer.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "stream_path"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STREAM_PATH_OPTIONS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:video-wireless-outline"

    def __init__(self, status: BridgeStatusCoordinator, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(status)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}{STREAM_PATH_UNIQUE_ID_SUFFIX}"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The first poll at once rather than an interval after the sensor is enabled.
        await self.coordinator.async_request_refresh()

    @property
    def _camera(self) -> dict:
        return (self.coordinator.data or {}).get(self._cam_id) or {}

    @property
    def native_value(self) -> str | None:
        return self._camera.get("path")

    @property
    def extra_state_attributes(self) -> dict:
        camera = self._camera
        return {
            "since": camera.get("since"),
            "last_fallback": camera.get("last_fallback"),
            "last_fallback_at": camera.get("last_fallback_at"),
        }
