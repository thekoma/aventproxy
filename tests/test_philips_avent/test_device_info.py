"""Tests for the shared device_info builder (issue #42: wrong hard-coded model)."""
from types import SimpleNamespace

from entity import build_device_info
from const import DOMAIN, PRODUCT_ID_TO_MODEL


def _coordinator(device_info, name="Nursery", display_name=None):
    return SimpleNamespace(camera_name=name, display_name=display_name or name, device_info=device_info)


class TestBuildDeviceInfo:
    def test_generic_model_for_unknown_product_id(self):
        """No more hard-coded SCD973: unknown productId gets the generic model."""
        info = build_device_info(_coordinator({"productId": "unknownproduct01"}), "cam1")
        assert info["model"] == "Avent Baby Monitor"

    def test_product_ids_named_as_the_philips_app_names_them(self):
        """The Philips app 1.9.1's string resources pair each productId with its models."""
        for product_id, model in (
            ("selj2idknqhjnids", "Avent SCD951/SCD953"),
            ("7d9t0rygsm7ztnww", "Avent SCD971/SCD973/SCD974"),
            ("3l0hsxadkjdhijpi", "Avent SCD641/SCD643"),
        ):
            assert build_device_info(_coordinator({"productId": product_id}), "cam1")["model"] == model

    def test_product_id_shared_by_other_models_stays_generic(self):
        """kzm54lhabeeucq5a: the app says SCD921/SCD923, an SCD973 and an SCD953P report it too."""
        info = build_device_info(_coordinator({"productId": "kzm54lhabeeucq5a"}), "cam1")
        assert info["model"] == "Avent Baby Monitor"

    def test_product_id_exposed_as_model_id(self):
        info = build_device_info(_coordinator({"productId": "selj2idknqhjnids"}), "cam1")
        assert info["model_id"] == "selj2idknqhjnids"

    def test_no_product_id_omits_model_id(self):
        info = build_device_info(_coordinator({}), "cam1")
        assert info["model"] == "Avent Baby Monitor"
        assert info.get("model_id") is None

    def test_identifiers_name_manufacturer(self):
        info = build_device_info(_coordinator({}, name="Monitor"), "bf3ca1e955a0361563hdwr")
        assert info["identifiers"] == {(DOMAIN, "bf3ca1e955a0361563hdwr")}
        assert info["name"] == "Monitor"
        assert info["manufacturer"] == "Philips"

    def test_mapped_product_id_wins_over_generic(self):
        """When a productId is confirmed to identify a model, the map takes over."""
        PRODUCT_ID_TO_MODEL["kx9f2mchbq7wetuz"] = "Avent SCD953"
        try:
            info = build_device_info(_coordinator({"productId": "kx9f2mchbq7wetuz"}), "cam1")
            assert info["model"] == "Avent SCD953"
        finally:
            del PRODUCT_ID_TO_MODEL["kx9f2mchbq7wetuz"]

    def test_none_device_info_is_tolerated(self):
        """Coordinator.device_info could be reset to None; don't crash."""
        info = build_device_info(_coordinator(None), "cam1")
        assert info["model"] == "Avent Baby Monitor"

    def test_same_named_camera_shows_its_display_name(self):
        coordinator = _coordinator(
            {}, name="Philips Avent Baby Monitor", display_name="Philips Avent Baby Monitor f6e5d4"
        )
        assert build_device_info(coordinator, "f6e5d4c3b2")["name"] == "Philips Avent Baby Monitor f6e5d4"
