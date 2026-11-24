"""Camera entity for Philips Avent Baby Monitor."""
from __future__ import annotations

import logging
import shlex

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image as ffmpeg_get_image
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_AAC_AUDIO,
    CONF_BRIDGE_HOST,
    CONF_BRIDGE_PORT,
    CONF_TALKBACK,
    DEFAULT_AAC_AUDIO,
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    DEFAULT_TALKBACK,
    DOMAIN,
    build_rtsp_url,
)
from .coordinator import PhilipsAventCoordinator
from .entity import build_device_info

try:  # Home Assistant 2026.11 and later
    from homeassistant.components.camera import CameraEntityCapabilities
except ImportError:  # an older core has no two-way audio to declare
    CameraEntityCapabilities = None

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    bridge_port = entry.options.get(CONF_BRIDGE_PORT, DEFAULT_BRIDGE_PORT)
    bridge_host = entry.options.get(CONF_BRIDGE_HOST, DEFAULT_BRIDGE_HOST)
    talkback = entry.options.get(CONF_TALKBACK, DEFAULT_TALKBACK)
    aac_audio = entry.options.get(CONF_AAC_AUDIO, DEFAULT_AAC_AUDIO)
    entities = []
    for cam_id, coordinator in data["coordinators"].items():
        entities.append(
            AventCamera(coordinator, cam_id, bridge_port, bridge_host, talkback, aac_audio=aac_audio)
        )
    async_add_entities(entities)


class AventCamera(Camera):
    """Camera entity pointing to the WebRTC bridge RTSP stream."""

    _attr_has_entity_name = True
    _attr_translation_key = "camera"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        coordinator: PhilipsAventCoordinator,
        cam_id: str,
        bridge_port: int = DEFAULT_BRIDGE_PORT,
        bridge_host: str = DEFAULT_BRIDGE_HOST,
        talkback: bool = DEFAULT_TALKBACK,
        *,
        aac_audio: bool = DEFAULT_AAC_AUDIO,
    ):
        super().__init__()
        self.coordinator = coordinator
        self._cam_id = cam_id
        self._attr_unique_id = f"{cam_id}_camera"
        url = (bridge_host, bridge_port, coordinator.camera_name, cam_id, coordinator.rtsp_path)
        self._stream_url = build_rtsp_url(*url)
        # The stream asks the bridge for the AAC copy of the audio while the
        # option is on, for Home Assistant's HLS; snapshots keep the plain
        # URL, so they start no encoder on the bridge.
        self._source_url = build_rtsp_url(*url, aac_audio=aac_audio)
        self._attr_device_info = build_device_info(coordinator, cam_id)
        if talkback and CameraEntityCapabilities is not None:
            # Home Assistant offers its microphone (a Labs preview, over WebRTC
            # only) to a camera that declares two-way audio. go2rtc sends it on
            # the bridge's RTSP backchannel, which the bridge advertises while
            # talkback is on.
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(two_way_audio=True)

    async def stream_source(self) -> str:
        return self._source_url

    async def async_camera_image(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        """Pull a single JPEG frame from the live RTSP stream.

        Required by the `camera.snapshot` service. Without this override the
        base class raises NotImplementedError. The helper runs ffmpeg under
        the hood; it shares the running bridge stream so it adds no extra
        load on the camera itself.
        """
        try:
            # haffmpeg runs shlex.split on the input source and passes it on
            # split when that gives more than one token, else unchanged after
            # "-i". With "-i" and the URL quoted, ffmpeg gets the exact URL for
            # any camera name (an apostrophe made shlex.split raise). Over TCP:
            # by default ffmpeg first has the bridge send the media over UDP to
            # the address the request came from, which is not Home Assistant's
            # behind a NAT (a published port), and its fallback to TCP comes
            # after the snapshot has already timed out.
            return await ffmpeg_get_image(
                self.hass,
                f"-rtsp_transport tcp -i {shlex.quote(self._stream_url)}",
                width=width,
                height=height,
            )
        except Exception:
            _LOGGER.exception("ffmpeg snapshot failed for %s", self._stream_url)
            return None
