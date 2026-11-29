"""Binary sensor entities for Philips Avent Baby Monitor."""
from __future__ import annotations

import logging
import time
from functools import partial

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import senseiq
from .const import (
    DOMAIN,
    DPS_ALARM_RECORD,
    DPS_ALERT_EVENT,
    DPS_CRY_DET_SWITCH,
    DPS_DECIBEL_EVENT,
    DPS_LULLABY_STATE,
    DPS_MOTION_SWITCH,
    DPS_SENSEIQ_STATUS,
)
from .coordinator import PhilipsAventCoordinator
from .entity import add_entities_when_ready, build_device_info, dps_present
from .events import (
    alarm_fires,
    cry_event_timestamp,
    motion_event_timestamp,
    pushed_alarm_record,
    pushed_decibel_event,
    sound_event_timestamp,
)

_LOGGER = logging.getLogger(__name__)

ALERT_CLEAR_SECONDS = 30


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for cam_id, coordinator in data["coordinators"].items():
        entities.extend([
            AventLullabyPlaying(coordinator, cam_id),
            AventMotionDetected(coordinator, cam_id),
            AventSoundDetected(coordinator, cam_id),
        ])
        add_entities_when_ready(coordinator, async_add_entities, [
            # SenseIQ presence and movement, from the live status (DPS 3).
            (dps_present(DPS_SENSEIQ_STATUS), partial(_two, AventBabyDetected, AventBabyMoving, coordinator, cam_id)),
            # Dedicated crying alert, on monitors advertising cry detection (DPS 12).
            (dps_present(DPS_CRY_DET_SWITCH), partial(_one, AventCryDetected, coordinator, cam_id)),
        ], entry.async_on_unload)
    async_add_entities(entities)


def _one(cls, coordinator: PhilipsAventCoordinator, cam_id: str) -> list:
    return [cls(coordinator, cam_id)]


def _two(first, second, coordinator: PhilipsAventCoordinator, cam_id: str) -> list:
    return [first(coordinator, cam_id), second(coordinator, cam_id)]


def _judge_alarm_record(
    coordinator: PhilipsAventCoordinator,
    timestamp: float | None,
    last_seen: float | None,
    fresh_dps: dict | None,
) -> tuple[bool, float | None]:
    """Whether a DPS 212 record fires a sensor, and the stamp to remember after it.

    The remembered stamp is the latest seen, fired or not, and never steps back.
    So a record the poll dropped as stale does not fire later when a push carries
    it, and a record from a clock that ran ahead fires once, not again after a
    correctly stamped one.
    """
    fires = alarm_fires(
        timestamp,
        last_seen,
        time.time(),
        pushed_alarm_record(fresh_dps, DPS_ALARM_RECORD),
        coordinator.camera_id,
        coordinator.camera_name,
    )
    if timestamp is not None and (last_seen is None or timestamp > last_seen):
        last_seen = timestamp
    return fires, last_seen


class AventLullabyPlaying(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "lullaby_playing"
    _attr_icon = "mdi:music"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_lullaby_playing"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def is_on(self) -> bool | None:
        dps = self.coordinator.data
        if dps and DPS_LULLABY_STATE in dps:
            return dps[DPS_LULLABY_STATE] == "playing"
        return None


class AventMotionDetected(CoordinatorEntity, BinarySensorEntity):
    """Motion alerts, from whichever DPS the monitor reports them on.

    Two mechanisms, because the family differs (issues #40, #42, #59, #61):

    - DPS 250 set to `motion_detection`, used by the SCD973 and SCD923 family.
      It is an event that the coordinator merges into persistent state, so only a
      payload that arrived since the last look counts; otherwise every cloud poll
      replays the last alert (the same defect fixed for sound in #65).
    - DPS 212, the alarm record the SCD951 and SCD953 family posts instead, which
      carries its own timestamp. That timestamp is what makes it usable on the
      cloud poll: the value stays in device state, so a polled record's freshness
      comes from the stamp. A record the LAN pushes is fresh by arrival, whatever
      the stamp says, unless the frame carries the whole state
      (`pushed_alarm_record`, `alarm_fires`).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "motion_detected"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_motion_detected"
        self._attr_device_info = build_device_info(coordinator, cam_id)
        self._is_on = False
        self._clear_unsub = None
        self._last_lan_update_sequence = coordinator.lan_update_sequence
        self._last_alarm_timestamp: float | None = None

    @property
    def available(self) -> bool:
        # Unavailable while the cloud that feeds it is down; see coordinator.alerts_heard.
        return super().available and self.coordinator.alerts_heard

    @property
    def is_on(self) -> bool:
        return self._is_on

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._motion_reported():
            self._is_on = True
            self._schedule_clear()
        self.async_write_ha_state()

    @callback
    def _motion_reported(self) -> bool:
        dps = self.coordinator.data or {}

        sequence = self.coordinator.lan_update_sequence
        fresh_dps = None
        if sequence != self._last_lan_update_sequence:
            self._last_lan_update_sequence = sequence
            fresh_dps = self.coordinator.last_lan_dps

        # The switch check is for DPS 250 only: the monitor also sets it on
        # sound-only triggers (a3c554c). DPS 212 names its own cause.
        if (
            fresh_dps
            and fresh_dps.get(DPS_ALERT_EVENT) == "motion_detection"
            and dps.get(DPS_MOTION_SWITCH, True)
        ):
            return True

        timestamp = motion_event_timestamp(dps.get(DPS_ALARM_RECORD))
        fires, self._last_alarm_timestamp = _judge_alarm_record(
            self.coordinator, timestamp, self._last_alarm_timestamp, fresh_dps
        )
        if fires:
            _LOGGER.debug(
                "Motion alarm record for %s at %s", self.coordinator.camera_name, timestamp
            )
        return fires

    @callback
    def _schedule_clear(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()
        self._clear_unsub = async_call_later(
            self.hass, ALERT_CLEAR_SECONDS, self._clear_alert
        )

    @callback
    def _clear_alert(self, _now=None) -> None:
        self._is_on = False
        self._clear_unsub = None
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()


class AventBabyDetected(CoordinatorEntity, BinarySensorEntity):
    """Whether SenseIQ currently sees the baby in the crib.

    Read from the live status (DPS 3): a reported breathing rate, or an ``r``
    flag that is not the "no baby" value. DPS 15 (``no_senseiq_signal``) looked
    like the right source but does not track live presence — it stayed set all
    night on hardware while breathing and sleep were reported — so it is not
    used here. The companion to the breathing and sleep sensors.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "baby_detected"
    _attr_icon = "mdi:baby-face-outline"
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_baby_detected"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def is_on(self) -> bool | None:
        present = senseiq.is_baby_present((self.coordinator.data or {}).get(DPS_SENSEIQ_STATUS))
        # When the LAN pushes stop, the last "present" value stays in the merged
        # state; past the staleness window it means the baby has left (#74).
        if present and self.coordinator.senseiq_status_stale:
            return False
        return present


class AventBabyMoving(CoordinatorEntity, BinarySensorEntity):
    """Whether SenseIQ currently sees the baby moving in the crib.

    The live ``r`` flag in DPS 3, without the latch the motion alert has: it
    follows the monitor's own reading, which arrives every few seconds over the
    LAN while the baby is in the SenseIQ zone (fork e6c864a).
    """

    _attr_has_entity_name = True
    _attr_translation_key = "baby_moving"
    _attr_icon = "mdi:baby"
    _attr_device_class = BinarySensorDeviceClass.MOVING

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_baby_moving"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def is_on(self) -> bool | None:
        moving = senseiq.is_baby_moving((self.coordinator.data or {}).get(DPS_SENSEIQ_STATUS))
        # Past the staleness window the pushes have stopped because the baby has left.
        if moving and self.coordinator.senseiq_status_stale:
            return False
        return moving


class AventSoundDetected(CoordinatorEntity, BinarySensorEntity):
    """Sound alerts, from whichever DPS the monitor reports them on.

    Same split as motion: a push of DPS 141, `decibel_upload` on the SCD973 and
    SCD923 family and "1" on the SCD860 (#59), and the timestamped DPS 212 alarm
    record on the SCD951 and SCD953 family, which names a noise alert `ipc_bang`
    (#42). Auto-clears after ALERT_CLEAR_SECONDS.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "sound_detected"
    _attr_device_class = BinarySensorDeviceClass.SOUND

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_sound_detected"
        self._attr_device_info = build_device_info(coordinator, cam_id)
        self._is_on = False
        self._clear_unsub = None
        self._last_lan_update_sequence = coordinator.lan_update_sequence
        self._last_alarm_timestamp: float | None = None

    @property
    def available(self) -> bool:
        # Unavailable while the cloud that feeds it is down; see coordinator.alerts_heard.
        return super().available and self.coordinator.alerts_heard

    @property
    def is_on(self) -> bool:
        return self._is_on

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._sound_reported():
            self._is_on = True
            self._schedule_clear()
        self.async_write_ha_state()

    @callback
    def _sound_reported(self) -> bool:
        sequence = self.coordinator.lan_update_sequence
        fresh_dps = None
        if sequence != self._last_lan_update_sequence:
            self._last_lan_update_sequence = sequence
            fresh_dps = self.coordinator.last_lan_dps

        # No sound-switch check, unlike motion: that one exists because DPS 250
        # also fires on sound-only triggers (a3c554c). Nothing like it has been
        # seen for DPS 141, which the monitor does not raise with sound off.
        if pushed_decibel_event(fresh_dps, DPS_DECIBEL_EVENT):
            return True

        dps = self.coordinator.data or {}
        timestamp = sound_event_timestamp(dps.get(DPS_ALARM_RECORD))
        fires, self._last_alarm_timestamp = _judge_alarm_record(
            self.coordinator, timestamp, self._last_alarm_timestamp, fresh_dps
        )
        return fires

    @callback
    def _schedule_clear(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()
        self._clear_unsub = async_call_later(
            self.hass, ALERT_CLEAR_SECONDS, self._clear_alert
        )

    @callback
    def _clear_alert(self, _now=None) -> None:
        self._is_on = False
        self._clear_unsub = None
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()


class AventCryDetected(CoordinatorEntity, BinarySensorEntity):
    """Crying alerts (``ipc_baby_cry`` / ``ipc_cry``): the SenseIQ family's cry
    detection, as a dedicated companion to "Sound Detected".

    Fires only on a cry, from the timestamped DPS 212 alarm record, and
    auto-clears after ALERT_CLEAR_SECONDS. "Sound Detected" still fires too, so
    remove the cry commands from SOUND_COMMANDS in events.py if you want strict
    separation instead.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "crying_detected"
    _attr_icon = "mdi:emoticon-cry-outline"
    _attr_device_class = BinarySensorDeviceClass.SOUND

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_crying_detected"
        self._attr_device_info = build_device_info(coordinator, cam_id)
        self._is_on = False
        self._clear_unsub = None
        self._last_lan_update_sequence = coordinator.lan_update_sequence
        self._last_alarm_timestamp: float | None = None

    @property
    def available(self) -> bool:
        # Unavailable while the cloud that feeds it is down; see coordinator.alerts_heard.
        return super().available and self.coordinator.alerts_heard

    @property
    def is_on(self) -> bool:
        return self._is_on

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._cry_reported():
            self._is_on = True
            self._schedule_clear()
        self.async_write_ha_state()

    @callback
    def _cry_reported(self) -> bool:
        dps = self.coordinator.data or {}
        sequence = self.coordinator.lan_update_sequence
        fresh_dps = None
        if sequence != self._last_lan_update_sequence:
            self._last_lan_update_sequence = sequence
            fresh_dps = self.coordinator.last_lan_dps
        timestamp = cry_event_timestamp(dps.get(DPS_ALARM_RECORD))
        fires, self._last_alarm_timestamp = _judge_alarm_record(
            self.coordinator, timestamp, self._last_alarm_timestamp, fresh_dps
        )
        if fires:
            _LOGGER.debug(
                "Cry alarm record for %s at %s", self.coordinator.camera_name, timestamp
            )
        return fires

    @callback
    def _schedule_clear(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()
        self._clear_unsub = async_call_later(
            self.hass, ALERT_CLEAR_SECONDS, self._clear_alert
        )

    @callback
    def _clear_alert(self, _now=None) -> None:
        self._is_on = False
        self._clear_unsub = None
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._clear_unsub:
            self._clear_unsub()
