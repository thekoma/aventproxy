"""The "Two-way audio over the LAN" option, from the options flow to the bridge JSON.

The Go side reads it as ``BridgeConfig.LanTalk`` (``lan_talk``) in
``cmd/addon/addon.go`` and uses it only for talkback on demand.
"""

import inspect
import json
import re
from pathlib import Path

import pytest
from const import CONF_LAN_TALK, CONF_TALKBACK, DEFAULT_LAN_TALK, DEFAULT_TALKBACK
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
        **BASE,
        talkback=options.get(CONF_TALKBACK, DEFAULT_TALKBACK),
        lan_talk=options.get(CONF_LAN_TALK, DEFAULT_LAN_TALK),
    )


class TestLanTalk:
    def test_values(self):
        assert CONF_LAN_TALK == "lan_talk"
        assert DEFAULT_LAN_TALK is False
        # payload.py imports nothing from const, so its default is a literal.
        assert inspect.signature(build_bridge_config).parameters["lan_talk"].default is DEFAULT_LAN_TALK

    @pytest.mark.parametrize(
        "options",
        [
            {},
            {CONF_TALKBACK: True},
            {CONF_TALKBACK: True, CONF_LAN_TALK: False},
            {CONF_TALKBACK: False, CONF_LAN_TALK: True},
            {CONF_LAN_TALK: True},
        ],
    )
    def test_not_written_unless_talkback_and_lan_talk(self, options):
        """Without both, the file stays as it was, so the bridge does not restart on upgrade."""
        config = config_from_options(options)
        assert "lan_talk" not in config
        assert config == build_bridge_config(**BASE, talkback=options.get(CONF_TALKBACK, DEFAULT_TALKBACK))

    def test_written_with_talkback(self):
        config = config_from_options({CONF_TALKBACK: True, CONF_LAN_TALK: True})
        assert config["lan_talk"] is True
        assert config["talkback"] is True

    def test_round_trip_through_the_file(self, tmp_path):
        path = tmp_path / "philips_avent_bridge_x.json"
        write_bridge_config_file(path, config_from_options({CONF_TALKBACK: True, CONF_LAN_TALK: True}))
        assert json.loads(path.read_text())["lan_talk"] is True

    def test_options_flow_offers_it(self):
        source = " ".join((COMPONENT / "config_flow.py").read_text(encoding="utf-8").split())
        assert "vol.Optional(CONF_LAN_TALK, default=current_lan_talk): bool" in source
        assert "current_lan_talk = self.config_entry.options.get(CONF_LAN_TALK, DEFAULT_LAN_TALK)" in source
        # Next to the talkback switch it depends on.
        assert re.search(
            r"vol\.Optional\(CONF_TALKBACK, default=current_talkback\): bool, "
            r"vol\.Optional\(CONF_LAN_TALK, default=current_lan_talk\): bool,",
            source,
        )

    def test_integration_writes_it(self):
        source = (COMPONENT / "__init__.py").read_text(encoding="utf-8")
        assert "lan_talk=entry.options.get(CONF_LAN_TALK, DEFAULT_LAN_TALK)" in source

    @pytest.mark.parametrize("path", STRINGS)
    def test_translated(self, path):
        step = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["options"]["step"]["init"]
        assert step["data"]["lan_talk"]
        assert step["data_description"]["lan_talk"]

    @pytest.mark.parametrize("path", STRINGS)
    def test_text_names_the_first_bridge_version(self, path):
        """An older bridge ignores the key, so the option text says which bridge honours it."""
        text = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["options"]["step"]["init"]["data_description"]["lan_talk"]
        assert BRIDGE_VERSION in text
        assert "on_demand" in text  # the add-on mode it needs

    def test_readme_names_the_first_bridge_version(self):
        readme = (COMPONENT.parent.parent / "README.md").read_text(encoding="utf-8")
        paragraph = next(p for p in readme.split("\n\n") if p.startswith("**Two-way audio over the LAN**"))
        assert f"Needs the bridge {BRIDGE_VERSION} or later; an older bridge ignores it." in paragraph
        assert "`lan_talk`" in paragraph
