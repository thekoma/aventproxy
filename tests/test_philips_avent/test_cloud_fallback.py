"""The "Cloud fallback" option, from the options flow to the bridge JSON.

The Go side reads it as ``BridgeConfig.CloudFallback`` (``cloud_fallback``) in
``cmd/addon/addon.go`` and checks it with ``rtsp.ParseCloudFallback``.
"""

import inspect
import json
import re
from pathlib import Path

import pytest
from const import (
    CLOUD_FALLBACK_OPTIONS,
    CLOUD_FALLBACK_WEBRTC,
    CLOUD_FALLBACK_WEBRTC_LAN,
    CONF_CLOUD_FALLBACK,
    DEFAULT_CLOUD_FALLBACK,
)
from payload import build_bridge_config, write_bridge_config_file

COMPONENT = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"
STRINGS = ["strings.json", "translations/en.json", "translations/fr.json"]
BRIDGE_VERSION = "2026.12.0"

BASE = {
    "signing_key": "sk", "sid": "eu166", "ecode": "E", "partner": "P",
    "app_key": "AK", "device_id": "D", "package_name": "pkg",
    "api_host": "a1.tuyaeu.com", "bridge_port": 38554,
    "cameras": [{"deviceId": "abc", "deviceName": "Cam"}],
}


def config_from_options(options: dict) -> dict:
    """What ``_write_bridge_config`` builds from the entry options."""
    return build_bridge_config(
        **BASE, cloud_fallback=options.get(CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK)
    )


class TestCloudFallback:
    def test_values(self):
        assert CONF_CLOUD_FALLBACK == "cloud_fallback"
        assert DEFAULT_CLOUD_FALLBACK == CLOUD_FALLBACK_WEBRTC == "webrtc"
        assert CLOUD_FALLBACK_WEBRTC_LAN == "webrtc_lan"
        assert CLOUD_FALLBACK_OPTIONS == ["webrtc", "webrtc_lan", "none"]
        # payload.py imports nothing from const, so its default is a literal.
        assert inspect.signature(build_bridge_config).parameters["cloud_fallback"].default == CLOUD_FALLBACK_WEBRTC

    @pytest.mark.parametrize("options", [{}, {CONF_CLOUD_FALLBACK: "webrtc"}])
    def test_default_is_not_written(self, options):
        """A bridge config without the option stays as it was, so the bridge does not restart on upgrade."""
        assert "cloud_fallback" not in config_from_options(options)
        assert config_from_options(options) == build_bridge_config(**BASE)

    def test_webrtc_lan_is_written(self):
        assert config_from_options({CONF_CLOUD_FALLBACK: "webrtc_lan"})["cloud_fallback"] == "webrtc_lan"

    @pytest.mark.parametrize("value", CLOUD_FALLBACK_OPTIONS)
    def test_round_trip_through_the_file(self, tmp_path, value):
        path = tmp_path / "philips_avent_bridge_x.json"
        write_bridge_config_file(path, config_from_options({CONF_CLOUD_FALLBACK: value}))
        assert json.loads(path.read_text()).get("cloud_fallback", "webrtc") == value

    def test_options_flow_offers_it(self):
        source = " ".join((COMPONENT / "config_flow.py").read_text(encoding="utf-8").split())
        assert re.search(
            r"vol\.Optional\(CONF_CLOUD_FALLBACK, default=current_cloud_fallback\): SelectSelector\( "
            r"SelectSelectorConfig\(options=CLOUD_FALLBACK_OPTIONS, translation_key=CONF_CLOUD_FALLBACK\)",
            source,
        )
        assert "CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK" in source

    def test_integration_writes_it(self):
        source = (COMPONENT / "__init__.py").read_text(encoding="utf-8")
        assert "cloud_fallback=entry.options.get(CONF_CLOUD_FALLBACK, DEFAULT_CLOUD_FALLBACK)" in source

    @pytest.mark.parametrize("path", STRINGS)
    def test_translated(self, path):
        strings = json.loads((COMPONENT / path).read_text(encoding="utf-8"))
        step = strings["options"]["step"]["init"]
        assert step["data"]["cloud_fallback"]
        assert "webrtc_lan_only" not in step["data"]
        assert sorted(strings["selector"]["cloud_fallback"]["options"]) == sorted(CLOUD_FALLBACK_OPTIONS)
        assert all(strings["selector"]["cloud_fallback"]["options"].values())

    @pytest.mark.parametrize("path", STRINGS)
    def test_text_names_the_first_bridge_version(self, path):
        """An older bridge ignores the key, so the option text says which bridge honours it."""
        step = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["options"]["step"]["init"]
        assert BRIDGE_VERSION in step["data_description"]["cloud_fallback"]

    def test_readme_names_the_first_bridge_version(self):
        readme = (COMPONENT.parent.parent / "README.md").read_text(encoding="utf-8")
        paragraph = next(p for p in readme.split("\n\n") if p.startswith("**Cloud fallback**"))
        assert f"Needs the bridge {BRIDGE_VERSION} or later; an older bridge ignores it." in paragraph
