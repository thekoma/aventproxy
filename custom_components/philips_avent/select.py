"""Select entities for Philips Avent Baby Monitor."""
from __future__ import annotations

import json
import logging
from functools import partial

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import audio
from .const import (
    DOMAIN,
    DPS_LIGHT_TIMER,
    DPS_LIGHT_TIMER_SWITCH,
    DPS_LULLABY_CONTROL,
    DPS_LULLABY_CURRENT,
    DPS_LULLABY_MODE,
    DPS_LULLABY_PLAY,
    DPS_LULLABY_TIMER,
    DPS_LULLABY_TIMER_SWITCH,
    DPS_MOTION_SENSITIVITY,
    DPS_SOUND_SENSITIVITY,
    LULLABY_BIZ_CODE,
    LULLABY_TRACK_MAP,
    TIMER_OPTIONS,
    TIMER_SECONDS_TO_LABEL,
    lullaby_report_id,
    lullaby_track_id,
    sensitivity_option,
    sensitivity_values,
)
from .coordinator import PhilipsAventCoordinator
from .entity import add_entities_when_ready, build_device_info, dps_present

_LOGGER = logging.getLogger(__name__)

PLAY_MODES = ["loop", "loop1", "shuffle"]
PLAY_MODE_LABELS = {"loop": "Loop All", "loop1": "Repeat One", "shuffle": "Shuffle"}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    entities = []
    for cam_id, coordinator in data["coordinators"].items():
        entities.append(AventLullabySelect(coordinator, cam_id))
        entities.append(AventRecordingSelect(coordinator, cam_id))
        entities.append(AventPlayModeSelect(coordinator, cam_id))
        entities.append(AventTimerSelect(
            coordinator, cam_id,
            None, "mdi:timer-music-outline",
            DPS_LULLABY_TIMER, DPS_LULLABY_TIMER_SWITCH, translation_key="lullaby_timer",
        ))
        entities.append(AventTimerSelect(
            coordinator, cam_id,
            None, "mdi:timer-outline",
            DPS_LIGHT_TIMER, DPS_LIGHT_TIMER_SWITCH, translation_key="night_light_timer",
        ))
        # Alert sensitivities, once the monitor reports them.
        add_entities_when_ready(coordinator, async_add_entities, [
            (dps_present(DPS_MOTION_SENSITIVITY), partial(
                _sensitivity, coordinator, cam_id, DPS_MOTION_SENSITIVITY, "motion_sensitivity", "mdi:motion-sensor")),
            (dps_present(DPS_SOUND_SENSITIVITY), partial(
                _sensitivity, coordinator, cam_id, DPS_SOUND_SENSITIVITY, "sound_sensitivity", "mdi:microphone-outline")),
        ], entry.async_on_unload)
    async_add_entities(entities)


def _sensitivity(coordinator, cam_id: str, dps_id: str, key: str, icon: str) -> list:
    return [AventSensitivitySelect(coordinator, cam_id, dps_id, key, icon)]


class AventSensitivitySelect(CoordinatorEntity, SelectEntity):
    """Motion or sound alert sensitivity: low, medium, high (the app's settings).

    The SCD860 has low and high only, so its select offers those two.

    Written like the alert switches, over the LAN when there is a session. A
    change made in the Philips app shows up with the next cloud poll while the
    cloud is polled, or earlier if the monitor pushes it over the LAN; behind a
    paused cloud poll it may not show up until the session ends.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str, dps_id: str, key: str, icon: str):
        super().__init__(coordinator)
        self._dps_id = dps_id
        self._attr_translation_key = key
        self._attr_icon = icon
        self._attr_unique_id = f"{cam_id}_{key}"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def _values(self) -> dict[str, str]:
        # Read each time: device_info comes from the cloud poll, which may answer after setup.
        return sensitivity_values((self.coordinator.device_info or {}).get("productId"))

    @property
    def options(self) -> list[str]:
        return list(self._values)

    @property
    def current_option(self) -> str | None:
        return sensitivity_option((self.coordinator.data or {}).get(self._dps_id), self._values)

    async def async_select_option(self, option: str) -> None:
        # set_dps shows the new value until the monitor confirms it.
        await self.coordinator.set_dps({self._dps_id: self._values[option]})


class AventLullabySelect(CoordinatorEntity, SelectEntity):
    """Lullaby picker: the 15 presets.

    Ids come from the camera's own catalogue when the cloud has handed it over,
    so presets play on any id block. Until then the built-in blocks are guessed
    from DPS 248, as before.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "lullaby_track"
    _attr_icon = "mdi:music-note"
    _preset = True

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_{self._attr_translation_key}"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    def _current_track_id(self) -> int | None:
        """The track id the camera last reported in DPS 248, if any."""
        return lullaby_report_id((self.coordinator.data or {}).get(DPS_LULLABY_CURRENT))

    @property
    def options(self) -> list[str]:
        return audio.track_options(self.coordinator.catalogue, preset=self._preset)

    @property
    def current_option(self) -> str | None:
        track_id = self._current_track_id()
        label = audio.track_labels(self.coordinator.catalogue or []).get(track_id)
        if label:
            return label if label in self.options else None
        track = LULLABY_TRACK_MAP.get(track_id) if self._preset else None
        return track[0] if track else None

    async def async_select_option(self, option: str) -> None:
        track_id = audio.track_id_for(option, self.coordinator.catalogue)
        if track_id is None:
            track_id = lullaby_track_id(option, self._current_track_id())
        if track_id is None:
            return
        # The monitor echoes the chosen track in DPS 248, not in the 202 written.
        await self.coordinator.set_dps(
            {
                DPS_LULLABY_PLAY: json.dumps({"bizcode": LULLABY_BIZ_CODE, "id": track_id}),
                DPS_LULLABY_CONTROL: "play",
            },
            optimistic={
                DPS_LULLABY_CURRENT: json.dumps({"bizcode": LULLABY_BIZ_CODE, "id": track_id, "errcode": 0})
            },
        )


class AventRecordingSelect(AventLullabySelect):
    """The camera's own recordings, which the app lists apart from the presets.

    The app plays a recording with the same DPS 202 command as a preset and
    stops it through DPS 201 like one. Unavailable while the camera holds none.
    """

    _attr_translation_key = "lullaby_recording"
    _attr_icon = "mdi:account-voice"
    _preset = False

    @property
    def available(self) -> bool:
        return super().available and bool(self.options)


class AventPlayModeSelect(CoordinatorEntity, SelectEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "play_mode"
    _attr_icon = "mdi:repeat"

    def __init__(self, coordinator: PhilipsAventCoordinator, cam_id: str):
        super().__init__(coordinator)
        self._attr_options = list(PLAY_MODE_LABELS.values())
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_play_mode"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def current_option(self) -> str | None:
        dps = self.coordinator.data
        if dps and DPS_LULLABY_MODE in dps:
            return PLAY_MODE_LABELS.get(dps[DPS_LULLABY_MODE])
        return None

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in PLAY_MODE_LABELS.items() if v == option), None)
        if mode is None:
            return
        await self.coordinator.set_dps({DPS_LULLABY_MODE: mode})


class AventTimerSelect(CoordinatorEntity, SelectEntity):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: PhilipsAventCoordinator, cam_id: str,
        name: str | None, icon: str, dps_timer: str, dps_switch: str,
        *, translation_key: str | None = None,
    ):
        super().__init__(coordinator)
        self._attr_options = list(TIMER_OPTIONS.keys())
        self._cam_id = cam_id
        self._dps_timer = dps_timer
        self._dps_switch = dps_switch
        if translation_key is not None:
            self._attr_translation_key = translation_key
        else:
            self._attr_name = name
        self._attr_icon = icon
        self._attr_unique_id = f"{cam_id}_{dps_timer}_timer"
        self._attr_device_info = build_device_info(coordinator, cam_id)

    @property
    def current_option(self) -> str | None:
        dps = self.coordinator.data
        if not dps:
            return None
        switch_on = dps.get(self._dps_switch)
        if not switch_on:
            return "Off"
        seconds = dps.get(self._dps_timer, 0)
        return TIMER_SECONDS_TO_LABEL.get(seconds, f"{seconds // 60} min")

    async def async_select_option(self, option: str) -> None:
        seconds = TIMER_OPTIONS.get(option, 0)
        if seconds == 0:
            await self.coordinator.set_dps({self._dps_switch: False})
        else:
            await self.coordinator.set_dps({self._dps_switch: True, self._dps_timer: seconds})
