"""The temperature alert and its limits."""

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest
from const import DOMAIN, DPS_TEMP_ALERT, DPS_TEMP_HIGH, DPS_TEMP_LOW, temp_alert_celsius, temp_alert_raw

from .ha_stand_in import home_assistant_installed, load

COMPONENT = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"


class TestTemperatureThreshold:
    def test_stored_hundredths_of_a_degree(self):
        assert temp_alert_celsius(2000) == 20.0
        assert temp_alert_celsius("1500") == 15.0
        assert temp_alert_celsius(None) is None
        assert temp_alert_celsius("x") is None

    def test_written_as_the_app_does(self):
        """The Philips app 1.9.1 writes a limit as degrees x 10^scale, with 233's schema scale (2) for 234 too."""
        assert (DPS_TEMP_ALERT, DPS_TEMP_HIGH, DPS_TEMP_LOW) == ("231", "233", "234")
        for celsius, raw in ((0, 0), (12, 1200), (20, 2000), (40, 4000)):
            assert temp_alert_raw(celsius) == raw

    def test_written_in_whole_degrees(self):
        assert temp_alert_raw(22) == 2200
        assert temp_alert_raw(18.0) == 1800
        assert temp_alert_raw(40) == 4000
        assert temp_alert_raw(temp_alert_celsius(2300)) == 2300

    def test_fractions_round_to_a_whole_degree(self):
        assert temp_alert_raw(26.667) == 2700  # 80 degrees F
        assert temp_alert_raw(22.4) == 2200
        assert temp_alert_raw(22.5) == 2300
        assert temp_alert_raw(temp_alert_celsius(2350)) == 2400


def test_translations():
    keys = {"switch": ("temp_alert",),
            "number": ("temp_high_threshold", "temp_low_threshold")}
    for name in ("strings.json", "translations/en.json", "translations/fr.json"):
        entity = json.loads((COMPONENT / name).read_text())["entity"]
        for platform, wanted in keys.items():
            for key in wanted:
                assert entity[platform][key]["name"], (name, platform, key)


class _Coordinator:
    """Stands in for the coordinator: set_dps records the write and, like the
    real one (`_apply_optimistic`), shows it through a new dict."""

    def __init__(self, data):
        self.data = data
        self.sent = []
        self.device_info = {}
        self.display_name = "Nursery"

    async def set_dps(self, dps, *, optimistic=None):
        self.sent.append(dps)
        if self.data is not None:
            self.data = {**self.data, **dps}


def _number_module(monkeypatch):
    names = type("Names", (), {"__getattr__": lambda self, name: name.lower()})()
    monkeypatch.setitem(sys.modules, "homeassistant.components.number", types.SimpleNamespace(
        NumberDeviceClass=names, NumberMode=names, NumberEntity=type("NumberEntity", (), {}),
    ))
    return load(monkeypatch, "number")


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
class TestThresholdEntity:
    def test_reads_degrees(self, monkeypatch):
        number = _number_module(monkeypatch)
        entity = number.AventTemperatureThreshold(_Coordinator({"233": 2400}), "cam", "233", "temp_high_threshold", "mdi:x")
        assert entity.native_value == 24.0

    def test_write_goes_through_the_coordinator(self, monkeypatch):
        number = _number_module(monkeypatch)
        coordinator = _Coordinator({"233": 2400})
        entity = number.AventTemperatureThreshold(coordinator, "cam", "233", "temp_high_threshold", "mdi:x")
        asyncio.run(entity.async_set_native_value(22))
        assert coordinator.sent == [{"233": 2200}]
        assert entity.native_value == 22.0

    def test_lower_limit_written_with_the_same_scale(self, monkeypatch):
        number = _number_module(monkeypatch)
        coordinator = _Coordinator({"234": 1600})
        entity = number.AventTemperatureThreshold(coordinator, "cam", "234", "temp_low_threshold", "mdi:x")
        asyncio.run(entity.async_set_native_value(15))
        assert coordinator.sent == [{"234": 1500}]

    def test_write_rounds_to_a_whole_degree(self, monkeypatch):
        number = _number_module(monkeypatch)
        coordinator = _Coordinator({"233": 2400})
        entity = number.AventTemperatureThreshold(coordinator, "cam", "233", "temp_high_threshold", "mdi:x")
        asyncio.run(entity.async_set_native_value(26.667))  # 80 degrees F
        assert coordinator.sent == [{"233": 2700}]

    def test_unique_id_is_the_data_point(self, monkeypatch):
        number = _number_module(monkeypatch)
        entity = number.AventTemperatureThreshold(_Coordinator({}), "cam", "234", "temp_low_threshold", "mdi:x")
        assert entity._attr_unique_id == "cam_234"

    def test_limits_are_configuration(self, monkeypatch):
        number = _number_module(monkeypatch)
        assert number.AventTemperatureThreshold._attr_entity_category == "config"  # the stand-in's EntityCategory.CONFIG


class _SetupCoordinator(_Coordinator):
    alert_detectors_exclusive = False

    def __init__(self, data):
        super().__init__(data)
        self.listeners = []

    def async_add_listener(self, listener):
        self.listeners.append(listener)
        return lambda: None


def _setup_switches(monkeypatch, coordinator):
    """The switches async_setup_entry adds for one camera, by translation key."""
    monkeypatch.setitem(sys.modules, "homeassistant.components.switch", types.SimpleNamespace(
        SwitchEntity=type("SwitchEntity", (), {}),
    ))
    switch = load(monkeypatch, "switch")
    hass = types.SimpleNamespace(data={DOMAIN: {"entry": {"coordinators": {"cam": coordinator}}}})
    entry = types.SimpleNamespace(entry_id="entry", async_on_unload=lambda unload: None)
    added = []
    asyncio.run(switch.async_setup_entry(hass, entry, added.extend))
    return added


def _temperature_switches(added):
    return [entity for entity in added if getattr(entity, "_attr_translation_key", None) == "temp_alert"]


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
class TestAlertSwitch:
    def test_configuration_switch_once_reported(self, monkeypatch):
        [entity] = _temperature_switches(_setup_switches(monkeypatch, _SetupCoordinator({"231": False})))
        assert entity._attr_entity_category == "config"  # the stand-in's EntityCategory.CONFIG
        assert entity._attr_unique_id == "cam_231"

    def test_not_created_without_the_data_point(self, monkeypatch):
        coordinator = _SetupCoordinator({"207": 2100})
        added = _setup_switches(monkeypatch, coordinator)
        assert _temperature_switches(added) == []
        # It follows when the monitor reports 231 later.
        coordinator.data = {**coordinator.data, "231": True}
        for listener in coordinator.listeners:
            listener()
        assert len(_temperature_switches(added)) == 1
