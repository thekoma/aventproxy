"""Tests for alert event payloads (issues #40, #42, #59, #61).

Both base64 samples are real DPS 212 values from diagnostics dumps: the motion
one from #61 (SCD951, motion sensor never fired) and the sound one from #42
(SCD953, the Philips app notified and Home Assistant showed nothing).
"""

import base64
import json

from events import (
    EVENT_MAX_AGE_SECONDS,
    FULL_STATE_MIN_KEYS,
    KNOWN_COMMANDS,
    LULLABY_SETTLE_SECONDS,
    alarm_fires,
    alert_selection,
    decode_event_payload,
    event_timestamp,
    is_new_event,
    lullaby_state_settled,
    motion_event_timestamp,
    poll_should_stay_fast,
    pushed_alarm_record,
    pushed_decibel_event,
    sound_event_timestamp,
)

# The slowest cloud poll, from coordinator.POLL_SLOW. Mirrored here because
# importing the coordinator needs a Home Assistant runtime.
POLL_SLOW_SECONDS = 120

# Verbatim from the #61 dump, DPS 212.
SCD951_MOTION = (
    "eyJ2IjoiNC4wIiwiYnVja2V0IjoidHktZXUtc3RvcmFnZTMwIiwiY21kIjoiaXBjX21vdGlvbiIsInR5cGUiOiJpbWFnZSIs"
    "IndpdGgiOiJyZXNvdXJjZSIsImFsYXJtIjp0cnVlLCJ0aW1lIjoxNzgzNjg2NTkxLCJmaWxlcyI6W1siL2M5YWE3Mi0yOTcz"
    "MjM3MzMtdGNkejUwYzlmNDdmYzM1ZWNjOGMvdW5pZnkvMTc4MzY4NjU5MS5qcGVnIiwiNmYyYzQxNzIxOGYyNDA4MiJdXX0="
)
MOTION_STAMP = 1783686591

# Verbatim from the #42 dump, DPS 212: the sound alert this family posts.
SCD953_SOUND = (
    "eyJ2IjoiNC4wIiwiYnVja2V0IjoidHktZXUtc3RvcmFnZTMwIiwiY21kIjoiaXBjX2JhbmciLCJ0eXBlIjoiaW1hZ2UiLCJ3"
    "aXRoIjoicmVzb3VyY2UiLCJhbGFybSI6dHJ1ZSwidGltZSI6MTc4NTQ3OTk0NiwiZmlsZXMiOltbIi9kYWEzMGUtMjk2OTIy"
    "MzA3LXRjZHpmYzJhNjQxN2M4OWM1M2I0L3VuaWZ5LzE3ODU0Nzk5NDYuanBlZyIsImEwYjMyMjMxYTQwMTRlYjkiXV19"
)
SOUND_STAMP = 1785479946


def encoded(payload: dict) -> str:
    return base64.b64encode(json.dumps(payload).encode()).decode()


class TestRealPayloadFromTheIssue:
    def test_decodes_the_scd951_record(self):
        payload = decode_event_payload(SCD951_MOTION)
        assert payload["cmd"] == "ipc_motion"
        assert payload["alarm"] is True
        assert payload["time"] == MOTION_STAMP

    def test_reads_it_as_a_motion_event(self):
        assert motion_event_timestamp(SCD951_MOTION) == MOTION_STAMP

    def test_is_not_read_as_a_sound_event(self):
        assert sound_event_timestamp(SCD951_MOTION) is None


class TestDecoding:
    def test_plain_json_is_accepted(self):
        assert decode_event_payload('{"cmd":"ipc_motion","time":5}')["time"] == 5

    def test_dict_passes_through(self):
        assert decode_event_payload({"cmd": "ipc_motion"})["cmd"] == "ipc_motion"

    def test_unreadable_values_yield_nothing(self):
        for value in ("", "   ", None, 0, [], "not base64 and not json", "eyJ==="):
            assert decode_event_payload(value) is None

    def test_base64_of_non_json_yields_nothing(self):
        assert decode_event_payload(base64.b64encode(b"hello").decode()) is None

    def test_json_that_is_not_an_object_yields_nothing(self):
        assert decode_event_payload("[1, 2, 3]") is None


class TestTimestamps:
    def test_seconds(self):
        assert event_timestamp({"time": MOTION_STAMP}) == MOTION_STAMP

    def test_milliseconds_are_converted(self):
        assert event_timestamp({"time": MOTION_STAMP * 1000}) == MOTION_STAMP

    def test_numeric_string(self):
        assert event_timestamp({"time": str(MOTION_STAMP)}) == MOTION_STAMP

    def test_missing_or_junk(self):
        assert event_timestamp({}) is None
        assert event_timestamp({"time": "yesterday"}) is None
        assert event_timestamp({"time": True}) is None
        assert event_timestamp({"time": 0}) is None
        assert event_timestamp(None) is None


class TestCommandMatching:
    def test_alarm_false_is_not_an_event(self):
        assert motion_event_timestamp(encoded({"cmd": "ipc_motion", "alarm": False, "time": 5})) is None

    def test_alarm_absent_still_counts(self):
        # Not every firmware sets the flag; the command is the signal.
        assert motion_event_timestamp(encoded({"cmd": "ipc_motion", "time": 5})) == 5

    def test_sound_commands(self):
        for cmd in ("ipc_sound", "ipc_decibel", "sound", "decibel"):
            assert sound_event_timestamp(encoded({"cmd": cmd, "time": 7})) == 7

    def test_command_is_case_insensitive(self):
        assert motion_event_timestamp(encoded({"cmd": "IPC_Motion", "time": 9})) == 9

    def test_unrelated_commands_are_ignored(self):
        # DPS 205 and 206 on the SCD860 carry payloads in the same shape.
        assert motion_event_timestamp(encoded({"v": "1.0", "power_off": "1"})) is None
        assert motion_event_timestamp(encoded({"v": "1.0", "ota": "1"})) is None
        assert sound_event_timestamp(encoded({"cmd": "ipc_motion", "time": 5})) is None


class TestPushedAlarms:
    """A record the LAN pushes is happening now; the camera's clock does not decide."""

    NOW = 1783686591.0

    def test_pushed_record_with_a_wrong_clock_fires(self):
        for stamp in (self.NOW - 86_400 * 365, 1.0, self.NOW + 3600):
            assert alarm_fires(stamp, None, self.NOW, pushed=True, camera_id="cam", camera_name="Monitor")

    def test_the_same_pushed_record_does_not_fire_twice(self):
        assert not alarm_fires(self.NOW - 5000, self.NOW - 5000, self.NOW, pushed=True, camera_id="cam", camera_name="Monitor")

    def test_a_clock_that_ran_ahead_does_not_block_later_pushes(self):
        ahead = self.NOW + 3600
        assert alarm_fires(self.NOW, ahead, self.NOW, pushed=True, camera_id="cam", camera_name="Monitor")

    def test_polled_record_keeps_the_age_check(self):
        assert not alarm_fires(self.NOW - EVENT_MAX_AGE_SECONDS - 1, None, self.NOW, pushed=False, camera_id="cam", camera_name="Monitor")
        assert alarm_fires(self.NOW - 10, None, self.NOW, pushed=False, camera_id="cam", camera_name="Monitor")
        assert not alarm_fires(self.NOW - 10, self.NOW - 10, self.NOW, pushed=False, camera_id="cam", camera_name="Monitor")

    def test_no_record_never_fires(self):
        assert not alarm_fires(None, None, self.NOW, pushed=True, camera_id="cam", camera_name="Monitor")

    def test_skew_logged_once_per_monitor_naming_it(self, caplog, monkeypatch):
        import events
        monkeypatch.setattr(events, "_clock_skew_noted", set())
        with caplog.at_level("INFO"):
            alarm_fires(1.0, None, self.NOW, True, "cam1", "Monitor")
            alarm_fires(2.0, 1.0, self.NOW, True, "cam1", "Monitor")
            # A second monitor with the same name gets its own line.
            alarm_fires(1.0, None, self.NOW, True, "cam2", "Monitor")
        skews = [r.getMessage() for r in caplog.records if "clock is off" in r.getMessage()]
        assert len(skews) == 2
        assert all("Monitor" in line for line in skews)


class TestFullStateFrames:
    """A LAN frame that carries the whole state holds the alarm slot, not news."""

    def test_a_small_push_with_212_is_news(self):
        assert pushed_alarm_record({"212": "x"}, "212")
        assert pushed_alarm_record({str(k): 0 for k in range(FULL_STATE_MIN_KEYS - 2)} | {"212": "x"}, "212")

    def test_a_full_state_frame_is_not(self):
        assert not pushed_alarm_record({str(k): 0 for k in range(FULL_STATE_MIN_KEYS - 1)} | {"212": "x"}, "212")

    def test_a_push_without_212_or_no_push_is_not(self):
        assert not pushed_alarm_record({"207": 2400}, "212")
        assert not pushed_alarm_record(None, "212")
        assert not pushed_alarm_record({}, "212")


class TestFreshness:
    NOW = 1783686591.0

    def test_a_recent_unseen_event_fires(self):
        assert is_new_event(self.NOW, None, self.NOW)

    def test_the_same_event_does_not_fire_twice(self):
        assert not is_new_event(self.NOW, self.NOW, self.NOW)

    def test_an_older_event_does_not_fire(self):
        assert not is_new_event(self.NOW - 10, self.NOW, self.NOW)

    def test_a_newer_event_fires(self):
        assert is_new_event(self.NOW + 5, self.NOW, self.NOW + 5)

    def test_history_does_not_fire_on_restart(self):
        # DPS 212 keeps the last alarm indefinitely, so a fresh install polling
        # for the first time must not report motion from last week.
        old = self.NOW - EVENT_MAX_AGE_SECONDS - 1
        assert not is_new_event(old, None, self.NOW)

    def test_the_age_boundary(self):
        assert is_new_event(self.NOW - EVENT_MAX_AGE_SECONDS, None, self.NOW)
        assert not is_new_event(self.NOW - EVENT_MAX_AGE_SECONDS - 0.1, None, self.NOW)

    def test_a_clock_running_ahead_still_reports(self):
        assert is_new_event(self.NOW + 3600, None, self.NOW)

    def test_no_timestamp_never_fires(self):
        assert not is_new_event(None, None, self.NOW)
        assert not is_new_event(None, self.NOW - 1000, self.NOW)


class TestRealSoundPayloadFromIssue42:
    """The SCD953 noise alert, which rc5 still dropped."""

    def test_sound_alarm_is_recognised(self):
        assert sound_event_timestamp(SCD953_SOUND) == SOUND_STAMP

    def test_it_does_not_fire_the_motion_sensor(self):
        assert motion_event_timestamp(SCD953_SOUND) is None

    def test_payload_says_what_the_monitor_meant(self):
        payload = decode_event_payload(SCD953_SOUND)
        assert payload["cmd"] == "ipc_bang"
        assert payload["alarm"] is True

    def test_a_cry_counts_as_sound_too(self):
        assert sound_event_timestamp(encoded({"cmd": "ipc_cry", "time": 5})) == 5


class TestFreshnessWindowCoversTheSlowPoll:
    """A real alarm must survive the gap between two cloud polls (#42).

    With the LAN client connected the coordinator polls every 120s, so a window
    shorter than that silently discards alarms that land between polls.
    """

    def test_window_is_wider_than_the_slowest_poll(self):
        assert EVENT_MAX_AGE_SECONDS > POLL_SLOW_SECONDS

    def test_alarm_seen_one_poll_later_still_counts(self):
        now = 2_000_000.0
        assert is_new_event(now - POLL_SLOW_SECONDS - 5, None, now)

    def test_yesterdays_alarm_is_still_ignored(self):
        now = 2_000_000.0
        assert not is_new_event(now - 86_400, None, now)


class TestUnmappedCommands:
    def test_known_vocabulary_is_the_union(self):
        assert "ipc_bang" in KNOWN_COMMANDS
        assert "ipc_motion" in KNOWN_COMMANDS

    def test_unmapped_command_is_logged_once(self, caplog):
        import logging

        import events

        events._seen_unknown_commands.clear()
        with caplog.at_level(logging.WARNING):
            payload = encoded({"cmd": "ipc_teleport", "time": 5})
            assert sound_event_timestamp(payload) is None
            assert motion_event_timestamp(payload) is None
        assert sum("ipc_teleport" in r.message for r in caplog.records) == 1

    def test_known_commands_are_not_logged(self, caplog):
        import logging

        import events

        events._seen_unknown_commands.clear()
        with caplog.at_level(logging.WARNING):
            motion_event_timestamp(SCD953_SOUND)
        assert not caplog.records


class TestPollInterval:
    """Why a LAN connection does not always earn the slow poll (#61, #42)."""

    def test_no_lan_always_polls_fast(self):
        assert poll_should_stay_fast(lan_connected=False, has_alarm_record=False)
        assert poll_should_stay_fast(lan_connected=False, has_alarm_record=True)

    def test_lan_earns_the_slow_poll_when_alerts_push(self):
        # SCD973 family: alerts arrive on DPS 250 and 141, which the LAN pushes.
        assert not poll_should_stay_fast(lan_connected=True, has_alarm_record=False)

    def test_lan_does_not_earn_it_when_alarms_live_in_dps_212(self):
        # SCD951 and SCD953: 212 never arrives over the LAN and holds only the
        # newest alarm, so a slow poll drops alerts on the floor.
        assert poll_should_stay_fast(lan_connected=True, has_alarm_record=True)


class TestLullabySettleWindow:
    """The spurious pair the camera sends at the end of a viewing session (#72).

    Measured on hardware: `246 'stopping'` followed by `246 'playing'` 270 to
    290 ms apart, four times in one evening, once leaving the sensor disagreeing
    with a silent room.
    """

    def test_a_pair_270ms_apart_never_settles(self):
        start = 1000.0
        # 'stopping' arrives and is held; 'playing' replaces it 0.27s later.
        assert not lullaby_state_settled("stopping", start, start + 0.27)

    def test_a_real_change_settles(self):
        start = 1000.0
        assert lullaby_state_settled("playing", start, start + LULLABY_SETTLE_SECONDS)
        assert lullaby_state_settled("playing", start, start + 5)

    def test_nothing_held_never_settles(self):
        assert not lullaby_state_settled(None, None, 1000.0)
        assert not lullaby_state_settled("playing", None, 1000.0)
        assert not lullaby_state_settled(None, 1000.0, 1005.0)

    def test_window_clears_the_measured_gaps_with_margin(self):
        # The widest spurious gap seen was 290 ms.
        assert LULLABY_SETTLE_SECONDS > 0.29 * 4

    def test_window_stays_short_enough_to_feel_immediate(self):
        assert LULLABY_SETTLE_SECONDS <= 3.0


class TestAlertSelection:
    """A 3.5 monitor detects motion or sound, never both (fork 04d6d28)."""

    def test_turning_one_on_clears_its_partner_first(self):
        assert list(alert_selection("134", "139").items()) == [("139", False), ("134", True)]
        assert list(alert_selection("139", "134").items()) == [("134", False), ("139", True)]

    def test_without_a_partner_the_write_is_what_it_always_was(self):
        assert alert_selection("134", None) == {"134": True}


class TestPushedDecibelEvent:
    """DPS 141 in a LAN push: `decibel_upload` on the SCD973 family, "1" on the SCD860 (#59)."""

    def test_decibel_upload_fires_in_any_frame(self):
        full = {str(key): 0 for key in range(200, 212)} | {"141": "decibel_upload"}
        assert pushed_decibel_event({"141": "decibel_upload"}, "141")
        assert pushed_decibel_event(full, "141")

    def test_one_fires_only_in_a_small_push(self):
        full = {str(key): 0 for key in range(200, 212)} | {"141": "1"}
        assert pushed_decibel_event({"141": "1"}, "141")
        assert pushed_decibel_event({"141": "1", "207": 1970}, "141")
        assert not pushed_decibel_event(full, "141")

    def test_other_values_and_no_push_fire_nothing(self):
        assert not pushed_decibel_event({"141": "0"}, "141")
        assert not pushed_decibel_event({"141": ""}, "141")
        assert not pushed_decibel_event({"207": 1970}, "141")
        assert not pushed_decibel_event({}, "141")
        assert not pushed_decibel_event(None, "141")
