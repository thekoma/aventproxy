"""Actions for Philips Avent Baby Monitor.

get_sleep_history returns the SenseIQ summaries of a range of days.

The phone app records up to two lullabies of the parents' own. upload_lullaby
fills one of those slots from an audio file instead; see audio.py for the
protocol. The recording then shows up in the lullaby recording select, and
delete_lullaby frees the slot again.
"""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import aiohttp
import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from . import audio, senseiq
from .api import TuyaAPIError
from .const import DOMAIN, DPS_VOICE_UPGRADE, VOICE_UPGRADE_SIGNAL

SERVICE_GET_SLEEP_HISTORY = "get_sleep_history"
SERVICE_UPLOAD_LULLABY = "upload_lullaby"
SERVICE_DELETE_LULLABY = "delete_lullaby"
ATTR_DEVICE_ID = "device_id"
ATTR_FILE = "file"
ATTR_NAME = "name"
ATTR_MAX_DURATION = "max_duration"
ATTR_RECORDING = "recording"

# The range is clipped to the cloud's 30 days anyway; this only rejects nonsense.
MAX_HISTORY_DAYS = 400

GET_SLEEP_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("start_date"): cv.date,
        vol.Optional("end_date"): cv.date,
    }
)
UPLOAD_SCHEMA = vol.Schema({
    vol.Required(ATTR_DEVICE_ID): cv.string,
    vol.Required(ATTR_FILE): cv.string,
    vol.Optional(ATTR_NAME): vol.All(cv.string, vol.Length(min=1, max=64)),
    vol.Optional(ATTR_MAX_DURATION, default=audio.DEFAULT_MAX_SECONDS): vol.All(
        vol.Coerce(int), vol.Range(min=1, max=600)
    ),
})
DELETE_SCHEMA = vol.Schema({
    vol.Required(ATTR_DEVICE_ID): cv.string,
    vol.Required(ATTR_RECORDING): cv.string,
})


def _coordinator_for_device(hass: HomeAssistant, device_id: str):
    """The coordinator of the monitor behind a device registry id."""
    device = dr.async_get(hass).async_get(device_id)
    cam_ids = {ident for domain, ident in (device.identifiers if device else ()) if domain == DOMAIN}
    for data in hass.data.get(DOMAIN, {}).values():
        coordinators = data.get("coordinators", {}) if isinstance(data, dict) else {}
        for cam_id in cam_ids:
            if cam_id in coordinators:
                return coordinators[cam_id]
    raise ServiceValidationError(f"{device_id} is not a Philips Avent monitor that is set up")


def check_range(start: date, end: date) -> None:
    """Reject a range the action will not fetch."""
    if end < start:
        raise ServiceValidationError("end_date is before start_date")
    if (end - start).days + 1 > MAX_HISTORY_DAYS:
        raise ServiceValidationError(f"At most {MAX_HISTORY_DAYS} days per call")


async def _tell_camera(coordinator) -> None:
    """Make the camera fetch its recordings again, then refresh the select."""
    await coordinator.set_dps({DPS_VOICE_UPGRADE: VOICE_UPGRADE_SIGNAL})
    await coordinator.refresh_catalogue(force=True)


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions once, for every config entry."""
    if hass.services.has_service(DOMAIN, SERVICE_GET_SLEEP_HISTORY):
        return

    async def get_sleep_history(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator_for_device(hass, call.data["device_id"])
        today = dt_util.now().date()
        requested: date = call.data["start_date"]
        end: date = min(call.data.get("end_date") or today, today)
        check_range(requested, end)
        start = senseiq.sleep_history_start(requested, today)
        days: dict[int, dict] = {}
        for begin, finish in senseiq.sleep_history_windows(start, end):
            try:
                result = await coordinator.api.get_sleep_days(coordinator.camera_id, begin, finish)
            except (TuyaAPIError, aiohttp.ClientError, TimeoutError) as err:
                raise HomeAssistantError(f"Sleep history for {begin}..{finish} failed: {err}") from err
            for day in senseiq.decode_sleep_days(result):
                days[day["date"]] = day
        return {
            "available_from": start.isoformat(),
            "days": [days[key] for key in sorted(days)],
        }

    async def upload_lullaby(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])
        path = Path(call.data[ATTR_FILE])
        if not path.is_absolute() or not await hass.async_add_executor_job(
            hass.config.is_allowed_path, str(path)
        ):
            raise ServiceValidationError(
                f"{path} is outside the folders Home Assistant may read. Put it under /media, "
                "or add its folder to allowlist_external_dirs"
            )
        if not await hass.async_add_executor_job(path.is_file):
            raise ServiceValidationError(f"{path} does not exist")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise HomeAssistantError("ffmpeg is needed to convert the file and was not found")

        name = call.data.get(ATTR_NAME) or path.stem
        try:
            pcm = await audio.decode_to_pcm(ffmpeg, str(path), call.data[ATTR_MAX_DURATION])
            audio_id = await audio.upload_recording(coordinator.api, coordinator.camera_id, pcm, name)
        except audio.RecordingError as err:
            raise HomeAssistantError(str(err)) from err
        except (TuyaAPIError, aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Uploading the lullaby failed: {err}") from err
        try:
            await _tell_camera(coordinator)
        except (TuyaAPIError, aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(
                f"{name} is stored as recording {audio_id}, but the camera could not be told to "
                f"fetch it: {err}"
            ) from err
        return {"id": audio_id, "name": name, "duration": audio.duration_ms(len(pcm)) / 1000}

    async def delete_lullaby(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator_for_device(hass, call.data[ATTR_DEVICE_ID])
        try:
            track = await audio.delete_recording(coordinator.api, coordinator.camera_id, call.data[ATTR_RECORDING])
            await _tell_camera(coordinator)
        except audio.RecordingError as err:
            raise ServiceValidationError(str(err)) from err
        except (TuyaAPIError, aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Deleting the lullaby failed: {err}") from err
        return {"id": track.id, "name": track.name}

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SLEEP_HISTORY,
        get_sleep_history,
        schema=GET_SLEEP_HISTORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UPLOAD_LULLABY, upload_lullaby,
        schema=UPLOAD_SCHEMA, supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_DELETE_LULLABY, delete_lullaby,
        schema=DELETE_SCHEMA, supports_response=SupportsResponse.OPTIONAL,
    )
