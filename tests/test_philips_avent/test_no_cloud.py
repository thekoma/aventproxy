"""Cloud fallback none: the LAN only, no talkback, and the options checks.

The bridge side is in avent-webrtc-bridge (pkg/rtsp/no_cloud.go, cmd/addon/addon.go).
"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from const import (
    CLOUD_FALLBACK_NONE,
    CONF_CLOUD_FALLBACK,
    CONF_LAN_STREAMING,
    CONF_TALKBACK,
    options_error,
    talkback_enabled,
)
from payload import build_bridge_config

from .ha_stand_in import PKG, PKG_DIR, _Names, home_assistant_installed, load

COMPONENT = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"
STRINGS = ["strings.json", "translations/en.json", "translations/fr.json"]

BASE = {
    "signing_key": "sk", "sid": "eu166", "ecode": "E", "partner": "P",
    "app_key": "AK", "device_id": "D", "package_name": "pkg",
    "api_host": "a1.tuyaeu.com", "bridge_port": 38554,
    "cameras": [{"deviceId": "abc", "deviceName": "Cam"}],
}


def flat(name: str) -> str:
    return " ".join((COMPONENT / name).read_text(encoding="utf-8").split())


class TestBridgeConfig:
    def test_none_is_written(self):
        config = build_bridge_config(**BASE, cloud_fallback="none")
        assert config["cloud_fallback"] == "none"

    def test_talkback_is_decided_in_one_place(self):
        """A source check: the bridge config's talkback comes from talkback_enabled, as the camera's does; payload.py keeps no copy."""
        assert "talkback=talkback_enabled(entry.options)," in flat("__init__.py")
        assert '"talkback": talkback,' in flat("payload.py")


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
class TestWrittenBridgeConfig:
    """What __init__.py's _write_bridge_config puts in the file, run against the stand-in."""

    @staticmethod
    def _written(monkeypatch, tmp_path, options):
        load(monkeypatch, "coordinator")
        monkeypatch.setattr(sys.modules["homeassistant.const"], "Platform", _Names(), raising=False)
        services = type(sys)(f"{PKG}.services")
        services.async_setup_services = None  # imported by __init__.py, not called here
        monkeypatch.setitem(sys.modules, f"{PKG}.services", services)
        spec = importlib.util.spec_from_file_location(PKG, PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)])
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, PKG, module)
        spec.loader.exec_module(module)

        entry = type("Entry", (), {"entry_id": "entry1", "data": {"sid": "sid"}, "options": options})()

        class Hass:
            config = type("Config", (), {"path": staticmethod(lambda *parts: str(tmp_path.joinpath(*parts)))})()
            # The entry is live, so the orphan clean-up keeps its file.
            config_entries = type("Entries", (), {"async_entries": staticmethod(lambda domain: [entry])})()

            async def async_add_executor_job(self, func, *args):
                return func(*args)

        api = type("Api", (), {"device_id": "dev"})()
        asyncio.run(module._write_bridge_config(Hass(), entry, api, [], {}))
        return json.loads((tmp_path / "philips_avent_bridge_entry1.json").read_text())

    def test_talkback_on_without_none(self, monkeypatch, tmp_path):
        assert self._written(monkeypatch, tmp_path, {CONF_TALKBACK: True})["talkback"] is True

    def test_none_turns_talkback_off(self, monkeypatch, tmp_path):
        config = self._written(monkeypatch, tmp_path, {CONF_TALKBACK: True, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE})
        assert config["cloud_fallback"] == "none"
        assert config["talkback"] is False


class TestTalkbackEnabled:
    @pytest.mark.parametrize(
        ("options", "want"),
        [
            ({}, False),
            ({CONF_TALKBACK: True}, True),
            ({CONF_TALKBACK: True, CONF_CLOUD_FALLBACK: "webrtc_lan"}, True),
            ({CONF_TALKBACK: True, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE}, False),
            ({CONF_TALKBACK: False, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE}, False),
        ],
    )
    def test_matrix(self, options, want):
        assert talkback_enabled(options) is want

    def test_camera_declares_two_way_audio_only_with_it(self):
        """The camera entity offers Home Assistant's microphone only when the bridge has talkback."""
        assert "talkback = talkback_enabled(entry.options)" in flat("camera.py")


class TestOptionsCheck:
    @pytest.mark.parametrize(
        "options",
        [
            {},
            {CONF_LAN_STREAMING: False},
            {CONF_LAN_STREAMING: False, CONF_CLOUD_FALLBACK: "webrtc"},
            {CONF_LAN_STREAMING: False, CONF_CLOUD_FALLBACK: "webrtc_lan"},
            {CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE},
            {CONF_LAN_STREAMING: True, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE},
            {CONF_LAN_STREAMING: True, CONF_TALKBACK: False, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE},
            {CONF_TALKBACK: True},
            {CONF_TALKBACK: True, CONF_CLOUD_FALLBACK: "webrtc_lan"},
        ],
    )
    def test_accepted(self, options):
        assert options_error(options) is None

    def test_none_without_lan_streaming_is_refused(self):
        assert options_error({CONF_LAN_STREAMING: False, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE}) == "no_cloud_needs_lan"

    def test_none_with_talkback_is_refused(self):
        options = {CONF_LAN_STREAMING: True, CONF_TALKBACK: True, CONF_CLOUD_FALLBACK: CLOUD_FALLBACK_NONE}
        assert options_error(options) == "no_cloud_no_talkback"

    def test_options_flow_checks_and_keeps_the_input(self):
        source = flat("config_flow.py")
        assert "if not (error := options_error(user_input)): return self.async_create_entry(" in source
        assert "data=rtsp_auth_options(user_input, self.config_entry.options) ) errors[\"base\"] = error" in source
        assert "data_schema=self.add_suggested_values_to_schema(vol.Schema(" in source
        assert "), user_input), errors=errors, )" in source

    @pytest.mark.parametrize("path", STRINGS)
    def test_error_and_value_translated(self, path):
        strings = json.loads((COMPONENT / path).read_text(encoding="utf-8"))
        assert strings["options"]["error"]["no_cloud_needs_lan"]
        assert strings["options"]["error"]["no_cloud_no_talkback"]
        assert strings["selector"]["cloud_fallback"]["options"]["none"]
