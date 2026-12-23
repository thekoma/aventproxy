"""Alert sensitivity: the app's low/medium/high as the Tuya enum the monitor stores."""

import asyncio
import json
from pathlib import Path

import pytest
from const import SENSITIVITY_VALUES, TWO_LEVEL_SENSITIVITY_VALUES, sensitivity_option, sensitivity_values

from .ha_stand_in import home_assistant_installed, load

COMPONENT = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"


def test_values_are_the_apps():
    """The Philips app 1.9.1 writes "0" for low, "1" for mid, "2" for high (MotionMonitorSensitivityMode,
    SoundSensitivityMode); "0" is not off."""
    assert SENSITIVITY_VALUES == {"low": "0", "medium": "1", "high": "2"}


def test_values_round_trip():
    for option, raw in SENSITIVITY_VALUES.items():
        assert sensitivity_option(raw) == option
        assert sensitivity_option(int(raw)) == option


def test_unknown_values():
    for bad in (None, "", "3", "high", 1.5):
        assert sensitivity_option(bad) is None, bad


def test_the_scd860_has_low_and_high_only():
    """Its app shows two levels, "0" low and "1" high; "2" falls back to low on the monitor (#59)."""
    assert sensitivity_values("hduoyookoe1b3in0") == {"low": "0", "high": "1"}
    assert sensitivity_option("1", TWO_LEVEL_SENSITIVITY_VALUES) == "high"
    assert sensitivity_option("2", TWO_LEVEL_SENSITIVITY_VALUES) is None


def test_other_and_unknown_products_keep_three_levels():
    for product_id in ("7d9t0rygsm7ztnww", "", None):
        assert sensitivity_values(product_id) == SENSITIVITY_VALUES, product_id


def test_translations_cover_every_option():
    for name in ("strings.json", "translations/en.json", "translations/fr.json"):
        selects = json.loads((COMPONENT / name).read_text())["entity"]["select"]
        for key in ("motion_sensitivity", "sound_sensitivity"):
            assert set(selects[key]["state"]) == set(SENSITIVITY_VALUES), (name, key)


class RecordingCoordinator:
    """Records writes; the real set_dps applies them to `data` itself (a new dict)."""

    def __init__(self, data, product_id=None):
        self.data = data
        self.device_info = {"productId": product_id} if product_id else {}
        self.sent = []

    async def set_dps(self, dps, *, optimistic=None):
        self.sent.append(dps)
        return {}


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
def test_select_writes_through_the_coordinator_only(monkeypatch):
    select = load(monkeypatch, "select")
    monkeypatch.setattr(select, "build_device_info", lambda coordinator, cam_id: None)
    coordinator = RecordingCoordinator({"106": "1"})
    entity = select.AventSensitivitySelect(coordinator, "cam", "106", "motion_sensitivity", "mdi:motion-sensor")
    assert entity.current_option == "medium"

    asyncio.run(entity.async_select_option("high"))

    assert coordinator.sent == [{"106": "2"}]
    # Entities never write into the coordinator's data themselves.
    assert coordinator.data == {"106": "1"}


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
def test_selects_are_configuration(monkeypatch):
    select = load(monkeypatch, "select")
    monkeypatch.setattr(select, "build_device_info", lambda coordinator, cam_id: None)
    entity = select.AventSensitivitySelect(RecordingCoordinator({"140": "0"}), "cam", "140", "sound_sensitivity", "mdi:x")
    assert entity._attr_entity_category == "config"  # the stand-in's EntityCategory.CONFIG


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
def test_scd860_select_writes_one_for_high(monkeypatch):
    select = load(monkeypatch, "select")
    monkeypatch.setattr(select, "build_device_info", lambda coordinator, cam_id: None)
    coordinator = RecordingCoordinator({"140": "1"}, product_id="hduoyookoe1b3in0")
    entity = select.AventSensitivitySelect(coordinator, "cam", "140", "sound_sensitivity", "mdi:x")
    assert entity.options == ["low", "high"]
    assert entity.current_option == "high"

    asyncio.run(entity.async_select_option("high"))

    assert coordinator.sent == [{"140": "1"}]


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
def test_options_follow_a_product_learned_after_setup(monkeypatch):
    select = load(monkeypatch, "select")
    monkeypatch.setattr(select, "build_device_info", lambda coordinator, cam_id: None)
    coordinator = RecordingCoordinator({"140": "1"})
    entity = select.AventSensitivitySelect(coordinator, "cam", "140", "sound_sensitivity", "mdi:x")
    assert entity.options == ["low", "medium", "high"]

    coordinator.device_info = {"productId": "hduoyookoe1b3in0"}

    assert entity.options == ["low", "high"]
    assert entity.current_option == "high"
