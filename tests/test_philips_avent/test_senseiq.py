"""Unit tests for the SenseIQ data-point decoders.

Import-clean like the other module tests: conftest.py puts the philips_avent
directory on sys.path, so ``senseiq`` imports without pulling in Home Assistant.

The fixtures are the exact DPS 3 / DPS 4 values captured from an SCD9xx (SenseIQ
product 7d9t0rygsm7ztnww).
"""
from datetime import date

import senseiq

# DPS 4 as it comes over the wire: base64 of an ASCII-hex string of the JSON.
DP4_RAW = (
    "N2IyMjczNzQyMjNhMzEzNzM4MzkzNDMwMzkzNzM5MzQyYzIyNzM2NDIyM2EzMTMwMzAzMzM4"
    "MmMyMjYzNzM3MzIyM2EyMjZjMjIyYzIyNjM3MzczNjQyMjNhMzYzMDJjMjI3MzczNjQyMjNh"
    "NWI3YjIyNjEyMjNhMzIzMTM2N2QyYzdiMjI2YzIyM2EzODM2N2QyYzdiMjI2MTIyM2EzOTM0"
    "MzY3ZDJjN2IyMjZjMjIzYTMzMzUzMDdkMmM3YjIyNjQyMjNhMzEzNzMxMzY3ZDJjN2IyMjZj"
    "MjIzYTM5MzI3ZDJjN2IyMjY0MjIzYTMzMzIzNzM0N2QyYzdiMjI2YzIyM2EzNDMwMzY3ZDJj"
    "N2IyMjY0MjIzYTMzMzQ3ZDJjN2IyMjZjMjIzYTMyMzczMTdkMmM3YjIyNjQyMjNhMzEzMDM3"
    "Mzc3ZDJjN2IyMjZjMjIzYTMxMzMzNzM3N2QyYzdiMjI2NDIyM2EzMTMzMzM3ZDVkN2Q="
)


def test_status_no_baby():
    out = senseiq.decode_status('{"r":"o","br":0}')
    assert out["breaths_per_minute"] is None  # 0 -> not reported
    assert out["state"] == "o"


def test_status_breathing():
    out = senseiq.decode_status('{"r":"i","br":42}')
    assert out["breaths_per_minute"] == 42
    assert out["state"] == "i"


def test_status_rejects_non_senseiq():
    assert senseiq.decode_status('{"foo":1}') is None
    assert senseiq.decode_status("") is None
    assert senseiq.decode_status(None) is None


def test_sleep_session_real_capture():
    s = senseiq.decode_sleep_session(DP4_RAW)
    assert s is not None
    assert s["start"] == 1789409794
    assert s["duration_seconds"] == 10038
    assert s["current_stage"] == "light"
    assert s["current_stage_seconds"] == 60
    # Timeline decoded in order, stage codes mapped.
    assert s["stages"][0] == {"stage": "awake", "seconds": 216}
    assert s["stages"][1] == {"stage": "light", "seconds": 86}
    assert s["stages"][4] == {"stage": "deep", "seconds": 1716}
    # Arithmetic invariant observed on hardware: sum(ssd) + cssd == sd.
    total = sum(x["seconds"] for x in s["stages"])
    assert total + s["current_stage_seconds"] == s["duration_seconds"]
    # Per-stage totals.
    assert s["totals_seconds"]["deep"] == 1716 + 3274 + 34 + 1077 + 133
    assert s["totals_seconds"]["awake"] == 216 + 946


def test_sleep_session_rejects_non_session():
    assert senseiq.decode_sleep_session('{"br":0}') is None
    assert senseiq.decode_sleep_session("not base64!!") is None
    assert senseiq.decode_sleep_session(None) is None


def test_is_baby_present():
    # Breathing reported -> present.
    assert senseiq.is_baby_present('{"r":"m","br":38}') is True
    # A present-state flag with no breathing yet -> present.
    assert senseiq.is_baby_present('{"r":"b","br":0}') is True
    assert senseiq.is_baby_present('{"r":"a","br":0}') is True
    # "o" = empty crib -> absent.
    assert senseiq.is_baby_present('{"r":"o","br":0}') is False
    # No SenseIQ status at all -> unknown.
    assert senseiq.is_baby_present(None) is None
    assert senseiq.is_baby_present('{"foo":1}') is None


def test_is_baby_moving():
    assert senseiq.is_baby_moving('{"r":"m","br":0}') is True
    assert senseiq.is_baby_moving('{"r":"b","br":21}') is False
    # Out of bed is not moving; the Baby Detected sensor says it is empty.
    assert senseiq.is_baby_moving('{"r":"o","br":0}') is False
    # No SenseIQ status, or no flag in it -> unknown.
    assert senseiq.is_baby_moving(None) is None
    assert senseiq.is_baby_moving("") is None
    assert senseiq.is_baby_moving('{"br":0}') is None


def test_sleep_session_rejects_negative_durations():
    # A malformed negative duration must not become a reading, and a negative
    # stage segment is dropped rather than skewing the totals.
    s = senseiq.decode_sleep_session(
        '{"st":1789409794,"sd":-5,"css":"l","cssd":-1,'
        '"ssd":[{"l":100},{"d":-20},{"a":50}]}'
    )
    assert s is not None
    assert s["duration_seconds"] is None
    assert s["current_stage_seconds"] is None
    assert s["stages"] == [{"stage": "light", "seconds": 100}, {"stage": "awake", "seconds": 50}]
    assert s["totals_seconds"] == {"awake": 50, "light": 100, "deep": 0, "out": 0, "settling": 0}


def test_session_end_and_active():
    s = senseiq.decode_sleep_session(DP4_RAW)
    end = senseiq.session_end_timestamp(s)
    assert end == 1789409794 + 10038
    # Fresh (end ~ now) reads active; a day-old session does not.
    assert senseiq.is_session_active(s, now=end + 10) is True
    assert senseiq.is_session_active(s, now=end + 86400) is False
    # A session far in the future is rejected as clock-skewed/malformed.
    assert senseiq.is_session_active(s, now=end - 86400) is False
    assert senseiq.is_session_active(None) is False


class TestSessionWhileInBed:
    """DPS 4 moves only when the stage changes; the live status bridges the gaps.

    On an SCD973 the stage sensor went unknown exactly 301 s after the last
    stage change, with the baby asleep in bed and DPS 3 still pushing ``b``.
    """

    def _session(self):
        s = senseiq.decode_sleep_session(DP4_RAW)
        return s, senseiq.session_end_timestamp(s)

    def test_a_baby_in_bed_since_before_the_last_update_keeps_it_running(self):
        s, end = self._session()
        an_hour_later = end + 3600
        assert senseiq.is_session_active(s, now=an_hour_later, in_bed_since=end - 1800) is True

    def test_without_the_baby_in_bed_it_ends_as_before(self):
        s, end = self._session()
        assert senseiq.is_session_active(s, now=end + 3600, in_bed_since=None) is False

    def test_a_baby_put_back_after_it_ended_does_not_revive_it(self):
        # Last night's session, and the baby put in bed for a nap this afternoon:
        # the nap is a new session, which the monitor reports as it starts.
        s, end = self._session()
        put_back = end + 6 * 3600
        assert senseiq.is_session_active(s, now=put_back + 60, in_bed_since=put_back) is False

    def test_clock_skew_between_monitor_and_home_assistant_is_tolerated(self):
        # Home Assistant saw the baby a minute after the monitor's last update,
        # as its clock runs ahead: the same stretch.
        s, end = self._session()
        assert senseiq.is_session_active(s, now=end + 3600, in_bed_since=end + 60) is True
        late = end + senseiq.SESSION_FUTURE_TOLERANCE_SECONDS + 1
        assert senseiq.is_session_active(s, now=end + 3600, in_bed_since=late) is False

    def test_a_session_from_the_future_stays_rejected(self):
        s, end = self._session()
        assert senseiq.is_session_active(s, now=end - 86400, in_bed_since=end - 90000) is False


# Real m.solution.sleep.session.day response captured 2026-09-16 (matches the app:
# in bed 11h29, asleep 10h32, deep 6h09, light 4h23, awake 55min).
SLEEP_DAY = [{"dt": 20260916, "totalSd": 41313, "sessions": [{
    "css": "o", "cssd": 0, "et": 1789535909, "sd": 41313, "st": 1789494596, "type": "0",
    "ssd": [{"a": 248}, {"l": 52}, {"a": 194}, {"l": 120}, {"d": 318}, {"l": 129},
            {"d": 4475}, {"l": 805}, {"d": 3340}, {"l": 1641}, {"d": 149}, {"l": 427},
            {"d": 1279}, {"l": 2322}, {"d": 1677}, {"l": 323}, {"d": 577}, {"l": 93},
            {"d": 467}, {"l": 1017}, {"d": 107}, {"l": 308}, {"d": 2212}, {"l": 1507},
            {"d": 254}, {"l": 348}, {"d": 1011}, {"l": 388}, {"d": 1212}, {"l": 1514},
            {"d": 797}, {"l": 265}, {"d": 1475}, {"l": 407}, {"d": 367}, {"l": 144},
            {"d": 190}, {"l": 614}, {"d": 391}, {"l": 277}, {"a": 306}, {"l": 135},
            {"d": 232}, {"l": 541}, {"d": 721}, {"l": 276}, {"d": 937}, {"l": 1601},
            {"a": 926}, {"l": 38}, {"a": 8}, {"l": 14}, {"a": 970}, {"l": 299},
            {"n": 14}, {"l": 97}, {"a": 10}, {"l": 18}, {"a": 4}, {"l": 60}, {"a": 665}],
}]}]


def test_decode_sleep_day():
    s = senseiq.decode_sleep_day(SLEEP_DAY, 20260916)
    assert s is not None
    assert s["date"] == 20260916
    assert s["in_bed_seconds"] == 41313          # 11h29 in bed
    assert s["deep_seconds"] == 22188            # 6h09
    assert s["light_seconds"] == 15780           # 4h23
    assert s["awake_seconds"] == 3331            # 55min
    assert s["no_signal_seconds"] == 14
    assert s["asleep_seconds"] == 15780 + 22188  # 10h32 light + deep
    assert s["start"] == 1789494596              # 19:49
    assert s["end"] == 1789535909                # 07:18
    assert s["session_count"] == 1
    # sum of every stage equals the time in bed
    tot = sum(s[k] for k in ("light_seconds", "deep_seconds", "awake_seconds", "no_signal_seconds"))
    assert tot == s["in_bed_seconds"]


def test_decode_sleep_day_rejects_empty():
    assert senseiq.decode_sleep_day([]) is None
    assert senseiq.decode_sleep_day(None) is None
    assert senseiq.decode_sleep_day([{"dt": 20260916, "sessions": []}]) is None


# Daily summary from an SCD971/26: breathing stats (`abr`, `brsd`) in every segment.
# Shape from a real capture, values made up.
SLEEP_DAY_WITH_BREATHING = [{"dt": 20261105, "sessions": [{
    "css": "o", "cssd": 0, "st": 1793828925, "et": 1793863694, "sd": 4200,
    "id": "0123456789abcdef01234567", "type": 0,
    "ssd": [
        {"a": 600, "abr": 27, "brsd": "5.227298"},
        {"abr": 27, "brsd": "5.226603", "l": 900},
        {"abr": 26, "brsd": "5.217472", "d": 1800},
        {"abr": 27, "brsd": "5.217563", "l": 600},
        {"a": 300, "abr": 28, "brsd": "5.213442"},
    ],
}]}]


def test_decode_sleep_day_segments_with_breathing_stats():
    s = senseiq.decode_sleep_day(SLEEP_DAY_WITH_BREATHING, 20261105)
    assert s is not None
    assert s["awake_seconds"] == 900
    assert s["light_seconds"] == 1500
    assert s["deep_seconds"] == 1800
    assert s["asleep_seconds"] == 3300
    tot = sum(s[k] for k in ("light_seconds", "deep_seconds", "awake_seconds", "no_signal_seconds"))
    assert tot == s["in_bed_seconds"]


def test_sleep_session_segments_with_breathing_stats():
    raw = {"st": 1793828925, "sd": 700, "css": "l", "cssd": 100,
           "ssd": [{"i": 200, "abr": 27, "brsd": "5.2"}, {"abr": 27, "brsd": "5.2", "d": 400}]}
    s = senseiq.decode_sleep_session(raw)
    assert s is not None
    assert s["stages"] == [{"stage": "settling", "seconds": 200}, {"stage": "deep", "seconds": 400}]
    assert s["totals_seconds"]["deep"] == 400


def test_segment_without_or_with_two_stage_codes_is_skipped():
    day = [{"dt": 20261105, "sessions": [{"st": 1, "et": 2, "sd": 100, "ssd": [
        {"abr": 27, "brsd": "5.2"},
        {"l": 50, "d": 50},
        {"d": -5, "abr": 27},
        {"l": 100, "abr": 27},
    ]}]}]
    s = senseiq.decode_sleep_day(day, 20261105)
    assert s is not None
    assert (s["light_seconds"], s["deep_seconds"]) == (100, 0)


class TestStatusStaleness:
    """When the LAN pushes of DPS 3 stop, the last status must not linger (#74)."""

    def test_fresh_push_is_not_stale(self):
        assert not senseiq.status_is_stale(True, last_status_push=100.0, now=130.0)

    def test_a_minute_without_a_push_is_stale(self):
        assert senseiq.status_is_stale(True, last_status_push=100.0, now=161.0)

    def test_exactly_at_the_window_is_not_stale_yet(self):
        assert not senseiq.status_is_stale(True, last_status_push=100.0, now=160.0)

    def test_never_judged_without_a_lan_session(self):
        # Cloud-only: DPS 3 comes with each poll, so there is no heartbeat to miss.
        assert not senseiq.status_is_stale(False, last_status_push=100.0, now=10_000.0)

    def test_never_judged_on_a_monitor_that_never_pushed_dps3(self):
        # A monitor whose LAN session never carries DPS 3 must keep its presence.
        assert not senseiq.status_is_stale(True, last_status_push=None, now=10_000.0)

    def test_window_is_configurable(self):
        assert senseiq.status_is_stale(True, last_status_push=0.0, now=11.0, stale_after=10)



def test_out_of_bed_and_settling_stages_are_named():
    # Seen on an SCD973 in the fork (e6c864a): `i` for the first minutes of a
    # session, later filed as `o`, out of bed. Unmapped, the stage read None.
    s = senseiq.decode_sleep_session('{"st":1789409794,"sd":400,"css":"i","cssd":100,"ssd":[{"o":180},{"l":120}]}')
    assert s["current_stage"] == "settling"
    assert s["stages"] == [{"stage": "out", "seconds": 180}, {"stage": "light", "seconds": 120}]
    assert s["totals_seconds"]["out"] == 180
    assert sum(seg["seconds"] for seg in s["stages"]) + s["current_stage_seconds"] == s["duration_seconds"]


def test_every_stage_has_a_translated_state():
    import json
    from pathlib import Path

    root = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"
    for path in (root / "strings.json", *sorted((root / "translations").glob("*.json"))):
        states = json.loads(path.read_text())["entity"]["sensor"]["sleep_stage"]["state"]
        assert set(states) == set(senseiq.SLEEP_STAGES), path.name


def test_sleep_history_windows():
    assert senseiq.sleep_history_windows(date(2026, 11, 1), date(2026, 11, 16)) == [
        ("20261101", "20261107"),
        ("20261108", "20261114"),
        ("20261115", "20261116"),
    ]
    assert senseiq.sleep_history_windows(date(2026, 11, 5), date(2026, 11, 5)) == [
        ("20261105", "20261105"),
    ]
    assert senseiq.sleep_history_windows(date(2026, 11, 6), date(2026, 11, 5)) == []


def test_decode_sleep_days_keeps_every_day_and_session_timeline():
    nap = {"st": 1793880000, "et": 1793885400, "sd": 5400,
           "ssd": [{"l": 600, "abr": 30, "brsd": "5.1"}, {"d": 4800, "abr": 29, "brsd": "5.0"}]}
    days = senseiq.decode_sleep_days([
        {"dt": 20261106, "sessions": [nap]},
        SLEEP_DAY_WITH_BREATHING[0],
        {"dt": 20261104, "sessions": []},
        "not a day",
    ])
    assert [d["date"] for d in days] == [20261105, 20261106]
    assert days[1]["sessions"][0]["stages"] == [
        {"stage": "light", "seconds": 600},
        {"stage": "deep", "seconds": 4800},
    ]
    assert days[0]["sessions"][0]["stages"][0] == {"stage": "awake", "seconds": 600}
    assert senseiq.decode_sleep_days(None) == []


def test_decode_sleep_days_keeps_a_repeated_date_once():
    record = SLEEP_DAY_WITH_BREATHING[0]
    assert len(senseiq.decode_sleep_days([record, record])) == 1


def test_sleep_history_start_stays_within_the_cloud_window():
    today = date(2026, 11, 5)
    assert senseiq.sleep_history_start(date(2026, 1, 1), today) == date(2026, 10, 7)
    assert senseiq.sleep_history_start(date(2026, 11, 1), today) == date(2026, 11, 1)
