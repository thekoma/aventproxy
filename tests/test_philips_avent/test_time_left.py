"""The lullaby and night light timers' time left: counted down here, not by the monitor."""

import asyncio
import json
from pathlib import Path

import pytest

from const import Countdown, lullaby_paused, lullaby_running, night_light_running, seconds_left

from .ha_stand_in import home_assistant_installed, load

COMPONENT = Path(__file__).parent.parent.parent / "custom_components" / "philips_avent"


class TestTimeLeft:
    def test_running_and_idle(self):
        assert seconds_left(5400) == 5400
        assert seconds_left("90") == 90
        assert seconds_left(-1) == 0      # the monitor's "not running"
        assert seconds_left(0) == 0

    def test_unknown(self):
        assert seconds_left(None) is None
        assert seconds_left("") is None


def test_translations():
    for name in ("strings.json", "translations/en.json", "translations/fr.json"):
        sensors = json.loads((COMPONENT / name).read_text())["entity"]["sensor"]
        for key in ("lullaby_time_left", "night_light_time_left"):
            assert sensors[key]["name"], (name, key)


class TestCountdown:
    """The monitor holds the set length until the timer ends; the countdown is ours."""

    def test_counts_down_from_the_first_report(self):
        c = Countdown()
        c.seen(1800, now=1000.0)
        assert c.left(1000.0) == 1800
        assert c.left(1000.0 + 22 * 60) == 480        # the case of 02-11: 1800 still reported
        c.seen(1800, now=1000.0 + 22 * 60)            # the same length again keeps the end
        assert c.left(1000.0 + 22 * 60) == 480
        assert c.left(1000.0 + 1800) == 0
        assert c.left(1000.0 + 5000) == 0

    def test_rounds_up(self):
        c = Countdown()
        c.seen(300, now=0.0)
        assert c.left(299.2) == 1

    def test_end_and_new_timer(self):
        c = Countdown()
        c.seen(300, now=0.0)
        c.seen(-1, now=100.0)                         # ended (or switched off): 0, no end
        assert c.left(100.0) == 0 and c.ends_at is None
        c.seen(300, now=200.0)                        # the same length again after an end: a new timer
        assert c.left(200.0) == 300

    def test_another_length_restarts(self):
        c = Countdown()
        c.seen(5400, now=0.0)
        c.seen(1800, now=60.0)
        assert c.left(60.0) == 1800

    def test_restored_end_kept_while_the_length_is_the_same(self):
        c = Countdown(1800, 1800.0)                   # saved before a restart
        c.seen(1800, now=900.0)
        assert c.left(900.0) == 900
        c = Countdown(1800, 1800.0)
        c.seen(5400, now=900.0)                       # changed while Home Assistant was down
        assert c.left(900.0) == 5400

    def test_a_start_with_the_same_length_counts_down(self):
        # 02-11-2026: 245 read 5400 with the lullaby stopped, the saved end of
        # an earlier run had passed, and a start at the same length showed 0.
        c = Countdown(5400, 1000.0)                   # restored, the end passed
        c.seen(5400, now=2000.0, running=False)       # reported while stopped
        assert c.left(2000.0) == 0 and c.ends_at is None
        c.seen(5400, now=3000.0, running=True)        # 246 "playing" (245 a moment later)
        assert c.left(3000.0) == 5400
        c.seen(5400, now=3000.2, running=True)        # the length again: same end
        assert c.left(3600.0) == 4800

    def test_a_stop_ends_the_countdown(self):
        c = Countdown()
        c.seen(1800, now=0.0, running=True)
        c.seen(1800, now=600.0, running=False)        # stopped before the timer ran out
        assert c.left(600.0) == 0
        c.seen(None, now=900.0, running=True)         # on again: a new run of the length
        assert c.left(900.0) == 1800

    def test_restored_end_kept_while_still_running(self):
        c = Countdown(1800, 1800.0)
        c.seen(1800, now=900.0, running=True)
        assert c.left(900.0) == 900

    def test_unknown_running_keeps_the_old_rule(self):
        c = Countdown(1800, 1800.0)
        c.seen(1800, now=900.0, running=None)         # 246 not reported
        assert c.left(900.0) == 900

    def test_a_pause_keeps_the_end(self):
        # The monitor's timer runs on through a pause (01-12-2026, TestMeasured).
        c = Countdown()
        c.seen(1800, now=0.0, running=True)
        c.seen(1800, now=60.0, running=False, paused=True)
        assert c.left(60.0) == 1740 and c.left(90.0) == 1710   # counts on while paused
        c.seen(1800, now=120.0, running=True)                 # resumed: the same end
        assert c.left(120.0) == 1680

    def test_a_stop_after_a_pause_ends_the_countdown(self):
        c = Countdown()
        c.seen(1800, now=0.0, running=True)
        c.seen(1800, now=60.0, running=False, paused=True)
        c.seen(1800, now=90.0, running=False)                 # Stop pressed while paused
        assert c.left(90.0) == 0 and c.ends_at is None
        c.seen(1800, now=120.0, running=True)                 # play: a new run
        assert c.left(120.0) == 1800

    def test_a_play_after_the_end_passed_during_a_pause_is_a_new_run(self):
        c = Countdown()
        c.seen(300, now=0.0, running=True)
        c.seen(300, now=60.0, running=False, paused=True)
        assert c.left(400.0) == 0
        c.seen(300, now=350.0, running=False, paused=True)    # still paused, the end passed
        assert c.ends_at is None
        c.seen(300, now=400.0, running=True)
        assert c.left(400.0) == 300

    def test_a_play_after_a_pause_that_outlasted_the_run_is_a_new_run(self):
        # No report between the pause and the Play (the monitor may send
        # nothing while paused): the Play itself drops the passed end.
        c = Countdown()
        c.seen(300, now=0.0, running=True)
        c.seen(300, now=60.0, running=False, paused=True)
        c.seen(300, now=400.0, running=True)
        assert c.left(400.0) == 300

    def test_the_end_reported_during_a_pause_ends_the_countdown(self):
        c = Countdown()
        c.seen(300, now=0.0, running=True)
        c.seen(300, now=60.0, running=False, paused=True)
        c.seen(0, now=300.0, running=False, paused=True)      # 245 back to 0
        assert c.left(300.0) == 0 and c.ends_at is None

    def test_a_stop_that_leaves_play_ends_the_countdown_at_once(self):
        # 201 "play" with 246 "stopping": a stop from the Philips app or the
        # parent unit, or a talk from the app (TestMeasured).
        c = Countdown()
        c.seen(1800, now=0.0, running=True)
        c.seen(1800, now=60.0, running=False, paused=lullaby_paused({"201": "play", "246": "stopping"}))
        assert c.left(60.0) == 0 and c.ends_at is None
        c.seen(1800, now=70.0, running=True)                  # plays again 10 s later: a new run
        assert c.left(70.0) == 1800

    def test_a_pause_with_no_run_starts_nothing(self):
        c = Countdown()
        c.seen(1800, now=0.0, running=False, paused=True)
        assert c.left(0.0) == 0 and c.ends_at is None

    def test_paused_from_the_data_points(self):
        # 246 reads "stopping" after a pause and after a stop; 201 reads "stop"
        # after a stop from Home Assistant, "pause" after a pause from Home
        # Assistant (both models), and "play" after a stop from the Philips
        # app or the parent unit (both models), during a talk from the app
        # (SCD923) and at the end of a run (where 245 reads 0).
        assert lullaby_paused({"201": "pause", "246": "stopping"}) is True
        assert lullaby_paused({"201": "play", "246": "stopping"}) is False      # an app or parent-unit stop, a talk
        assert lullaby_paused({"201": "stop", "246": "stopping"}) is False
        assert lullaby_paused({"201": "pause", "246": "stopping", "243": False}) is False
        assert lullaby_paused({"246": "stopping"}) is False                     # no 201: a stop, as before
        assert lullaby_paused({}) is False and lullaby_paused(None) is False

    def test_lullaby_and_night_light_count_down_apart(self):
        # Both on at once: each countdown follows its own data points.
        lullaby, light = Countdown(), Countdown()
        dps = {"245": 1800, "246": "playing", "242": 600, "138": True}
        lullaby.seen(dps["245"], now=0.0, running=lullaby_running(dps))
        light.seen(dps["242"], now=0.0, running=night_light_running(dps))
        assert (lullaby.left(300.0), light.left(300.0)) == (1500, 300)
        dps = {**dps, "138": False}                   # the light ends first
        lullaby.seen(dps["245"], now=600.0, running=lullaby_running(dps))
        light.seen(dps["242"], now=600.0, running=night_light_running(dps))
        assert (lullaby.left(600.0), light.left(600.0)) == (1200, 0)

    def test_running_from_the_data_points(self):
        assert lullaby_running({"246": "playing"}) is True
        assert lullaby_running({"246": "stopping"}) is False
        assert lullaby_running({"246": "paused"}) is False
        assert lullaby_running({}) is None and lullaby_running(None) is None
        assert night_light_running({"138": True}) is True
        assert night_light_running({"138": False}) is False
        assert night_light_running({"138": "1"}) is None

    def test_no_countdown_with_the_timer_switched_off(self):
        # 245 and 242 may hold the set length whatever the timer switch says; with
        # the switch off the lullaby plays and the light stays on until stopped.
        assert lullaby_running({"246": "playing", "243": False}) is False
        assert lullaby_running({"246": "playing", "243": True}) is True
        assert night_light_running({"138": True, "241": False}) is False
        assert night_light_running({"138": True, "241": True}) is True
        c = Countdown()
        c.seen(5400, now=0.0, running=lullaby_running({"246": "playing", "243": False}))
        assert c.left(60.0) == 0

    def test_unknown_before_any_report(self):
        c = Countdown()
        assert c.left(0.0) is None
        c.seen(None, now=0.0)
        c.seen("", now=0.0)
        assert c.left(0.0) is None


def at(clock: str) -> float:
    """A logged time of day (HH:MM:SS) in seconds."""
    hours, minutes, seconds = (int(part) for part in clock.split(":"))
    return hours * 3600.0 + minutes * 60 + seconds


class Replay:
    """Feeds a recorded sequence to a Countdown the way the sensor does.

    Each step merges the data points that changed into what the coordinator
    holds and lets the countdown see the result.
    """

    def __init__(self, data: dict, key: str = "245", running=lullaby_running, paused=lullaby_paused):
        self.data, self.key, self.running, self.paused = dict(data), key, running, paused
        self.countdown = Countdown()

    def step(self, clock: str, changed: dict | None = None) -> "Replay":
        self.data.update(changed or {})
        self.countdown.seen(self.data.get(self.key), at(clock), self.running(self.data), self.paused(self.data))
        return self

    def left(self, clock: str) -> int | None:
        return self.countdown.left(at(clock))


# A button's optimistic write (coordinator._apply_optimistic, LULLABY_STATE_MAP).
PLAY = {"201": "play", "246": "playing"}
PAUSE = {"201": "pause", "246": "stopping"}
STOP = {"201": "stop", "246": "stopping"}


class TestMeasured:
    """Sequences recorded on two real monitors on 01-12-2026, over the LAN.

    Monitor state sampled every 10 s with a 5-minute timer, a command at its
    logged time with the button's optimistic write (PLAY, PAUSE, STOP), a
    report at the first sample that showed it. 201 echoed the command on the
    SCD951; on the SCD923 it read "play" once it played on, or again, after a
    pause and "stop" after a stop. A sample trails the event by up to 10 s, so
    the ends compare within 10 s. The live runs and the talk were sampled
    every 2 s.
    """

    def test_scd951_a_pause_keeps_the_end(self):
        # Paused for 60 s and resumed; the run ended 5:00 after the first play.
        r = Replay({"243": True, "244": 300, "245": 0, "246": "stopping", "201": "play"})
        r.step("08:52:02", PLAY).step("08:52:12", {"245": 300})
        r.step("08:53:03", PAUSE).step("08:53:13")
        assert r.left("08:53:13") == 239                       # counts on while paused
        r.step("08:54:03", PLAY).step("08:54:13")
        r.step("08:56:56")                                     # the last sample still playing
        assert at("08:56:56") - 10 <= r.countdown.ends_at <= at("08:57:06") + 10
        assert r.left("08:56:56") <= 16                        # the sensor in #139 had 2.2 min
        r.step("08:57:06", {"245": 0, "246": "stopping"})
        assert r.left("08:57:06") == 0 and r.countdown.ends_at is None

    def test_scd923_resumes_by_itself_after_a_pause_and_keeps_the_end(self):
        # The SCD923 played again 19 s after the pause without a command, and
        # ended 5:00 to 5:07 after the first play. 201 was not logged in this
        # run; in the 2 s run below it read "pause" until the self-resume.
        r = Replay({"243": True, "244": 300, "245": 1800, "246": "stopping", "201": "play"})
        r.step("08:43:31", PLAY).step("08:43:42", {"245": 300})
        r.step("08:44:33", PAUSE).step("08:44:44")
        r.step("08:44:54", {"246": "playing", "201": "play"})
        r.step("08:45:35", PLAY)                               # Play pressed while it played
        r.step("08:48:28")
        assert at("08:48:31") - 10 <= r.countdown.ends_at <= at("08:48:38") + 10
        assert r.left("08:48:28") <= 14                        # the sensor in #139 had 1.5 min
        r.step("08:48:38", {"245": 0, "246": "stopping"})
        assert r.left("08:48:38") == 0

    def test_scd923_a_pause_then_a_stop_and_a_play(self):
        # The SCD923 run of 01-12-2026: paused at 09:13:17 and played on, or
        # again (201 "play"), within 8 s; stopped at 09:13:58 (201 "stop");
        # played again at 09:14:18, and that run ended between 09:19:16 and
        # 09:19:26.
        r = Replay({"243": True, "244": 300, "245": 0, "246": "stopping", "201": "play"})
        r.step("09:12:46", PLAY).step("09:12:56", {"245": 300})
        first_end = r.countdown.ends_at
        r.step("09:13:17", PAUSE).step("09:13:25", {"201": "play", "246": "playing"})
        assert r.countdown.ends_at == first_end                # the sensor in #139 restarted at 5.0
        r.step("09:13:58", STOP).step("09:14:08")
        assert r.left("09:14:08") == 0 and r.countdown.ends_at is None
        r.step("09:14:18", PLAY).step("09:14:28")
        assert at("09:19:16") - 10 <= r.countdown.ends_at <= at("09:19:26") + 10
        r.step("09:19:26", {"245": 0, "246": "stopping"})      # 201 still "play"
        assert r.left("09:19:26") == 0 and r.countdown.ends_at is None

    def test_scd923_a_stop_from_the_philips_app_clears_the_end(self):
        # 10:27:03 (Home Assistant's logbook): the app's stop left 201 at
        # "play", 246 "stopping", 245 the time left (1762 of a 30-minute
        # timer); still stopped 24 s later. The start of the run is not
        # logged; 10:26:25 fits 1762 s left at 10:27:03.
        r = Replay({"243": True, "244": 1800, "245": 1800, "246": "stopping", "201": "stop"})
        r.step("10:26:25", PLAY)
        r.step("10:27:03", {"246": "stopping", "245": 1762})
        assert r.left("10:27:03") == 0 and r.countdown.ends_at is None
        r.step("10:27:27")                                     # still stopped
        r.step("10:28:00", {"246": "playing", "245": 1800})    # play: a new run (assumed)
        assert r.left("10:28:00") == 1800

    def test_scd923_live_run_a_pause_with_its_self_resume_then_an_app_stop(self):
        # 12:33-12:37, sampled every 2 s, the previous rule fed live: 201 read
        # "pause" through the pause and "play" only with 246 "playing" again,
        # 22 s later; the end stayed 5:00 after the Play. Then the app's stop:
        # 201 "play", 245 the time left (111).
        r = Replay({"243": True, "244": 300, "245": 1762, "246": "stopping", "201": "play"})
        r.step("12:33:01", {"245": 300, "246": "playing"})
        r.step("12:33:05", {"201": "pause", "246": "stopping"}).step("12:33:25")
        assert r.left("12:33:25") == 276
        r.step("12:33:27", {"201": "play", "246": "playing"})
        assert abs(r.countdown.ends_at - at("12:38:01")) <= 1
        r.step("12:36:14", {"246": "stopping", "245": 111})
        assert r.left("12:36:14") == 0 and r.countdown.ends_at is None

    def test_scd923_live_run_a_stop_on_the_parent_unit(self):
        # 12:39-12:41, sampled every 2 s: the Play brought the old 111 for
        # 2 s, then 300; the parent unit's stop left 201 at "play" and 245 at
        # 300.
        r = Replay({"243": True, "244": 300, "245": 111, "246": "stopping", "201": "play"})
        r.step("12:39:34", {"246": "playing"})
        assert r.left("12:39:34") == 111
        r.step("12:39:36", {"245": 300})
        r.step("12:40:20")
        assert r.left("12:40:20") == 256
        r.step("12:40:22", {"246": "stopping"})
        assert r.left("12:40:22") == 0 and r.countdown.ends_at is None

    def test_scd951_live_run_an_app_stop_and_a_parent_unit_stop(self):
        # 12:48-12:51, sampled every 2 s: both stops left 201 at "play" as on
        # the SCD923 (the app's with 245 the time left, the parent unit's with
        # 245 at 300), and the Play between them was a new run.
        r = Replay({"243": True, "244": 300, "245": 300, "246": "stopping", "201": "play"})
        r.step("12:48:31", {"246": "playing"})
        r.step("12:49:27", {"245": 246})
        r.step("12:49:29", {"246": "stopping"})
        assert r.left("12:49:29") == 0 and r.countdown.ends_at is None
        r.step("12:50:05", {"245": 300, "246": "playing"})
        assert r.left("12:50:05") == 300
        r.step("12:50:13", {"246": "stopping"})
        assert r.left("12:50:13") == 0 and r.countdown.ends_at is None

    def test_scd923_a_talk_from_the_app_restarts_the_run_at_the_resume(self):
        # 13:03-13:11, sampled every 2 s: a 45 s talk from the Philips app
        # interrupted the lullaby (201 "play", 246 "stopping", 245 300), and
        # it played again by itself; 245 read 0 at 13:10:37 and 246
        # "stopping" at 13:10:39, 5:00 after the resume, not after the Play.
        r = Replay({"243": True, "244": 300, "245": 300, "246": "stopping", "201": "play"})
        r.step("13:03:33", {"246": "playing"})
        r.step("13:04:55", {"246": "stopping"})
        assert r.left("13:04:55") == 0 and r.countdown.ends_at is None
        r.step("13:05:40", {"246": "playing"})                 # the talk is over: a new run
        assert r.left("13:08:33") == 127                       # the old end has passed
        assert abs(r.countdown.ends_at - at("13:10:39")) <= 2
        r.step("13:10:37", {"245": 0})
        assert r.left("13:10:37") == 0
        r.step("13:10:39", {"246": "stopping"})
        assert r.left("13:10:39") == 0 and r.countdown.ends_at is None

    def test_scd951_live_run_a_pause_and_a_pause_past_the_end(self):
        # A run of this rule's predecessor on an SCD951 (10:25-10:37, sampled
        # every 2 s): paused 30 s and resumed, the end came 5:01 after the
        # Play; then paused 60 s into a second run and left paused, and 245
        # read 0 at 5:01, still paused; Play after it started a new run (245
        # 300); Stop at 10:37:20.
        r = Replay({"243": True, "244": 300, "245": 0, "246": "stopping", "201": "play"})
        r.step("10:25:00", PLAY).step("10:25:02", {"245": 300})
        r.step("10:26:00", PAUSE).step("10:26:30", PLAY)
        r.step("10:29:59")
        assert at("10:29:59") <= r.countdown.ends_at <= at("10:30:01") + 2
        r.step("10:30:01", {"245": 0}).step("10:30:03", {"246": "stopping"})
        assert r.left("10:30:03") == 0
        r.step("10:30:40", PLAY).step("10:30:41", {"245": 300})
        r.step("10:31:40", PAUSE).step("10:35:39")
        assert at("10:35:39") <= r.countdown.ends_at <= at("10:35:41") + 2
        r.step("10:35:41", {"245": 0})
        assert r.left("10:35:41") == 0 and r.countdown.ends_at is None
        r.step("10:36:40", PLAY).step("10:36:42", {"245": 300})
        assert r.left("10:36:42") == 300
        r.step("10:37:20", STOP)
        assert r.left("10:37:20") == 0

    def test_scd951_a_stop_and_a_play_start_a_new_run(self):
        # Stopped after a minute, played again 31 s later: the run ended 5:00
        # after the second play.
        r = Replay({"243": True, "244": 300, "245": 0, "246": "stopping", "201": "play"})
        r.step("09:00:39", PLAY).step("09:00:49", {"245": 300})
        r.step("09:01:40", STOP).step("09:01:50")
        assert r.left("09:01:50") == 0
        r.step("09:02:11", PLAY).step("09:02:21")
        r.step("09:07:05")
        assert abs(r.countdown.ends_at - at("09:07:11")) <= 10
        r.step("09:07:15", {"245": 0, "246": "stopping"})
        assert r.left("09:07:15") == 0

    def test_scd951_no_countdown_with_the_timer_switched_off(self):
        # 245 kept 300 from the run before while it played with 243 off.
        r = Replay({"243": True, "244": 5400, "245": 300, "246": "stopping", "201": "stop"})
        r.step("09:12:47", {"243": False}).step("09:12:47", PLAY).step("09:13:00")
        assert r.left("09:13:00") == 0 and r.countdown.ends_at is None
        r.step("09:13:31", STOP).step("09:13:42")
        assert r.left("09:13:42") == 0

    def test_scd951_a_new_length_and_the_light_off_and_on_mid_run(self):
        # The SCD951 run of 01-12-2026: lullaby and light on 5-minute timers
        # from 09:13:46.
        # At 09:14:50 the light was switched off (242 still read 300 at
        # 09:14:52) and the lullaby timer set to 10 min (245 read 600 at
        # 09:15:02); the light went on again at 09:15:02. The light went off
        # between 09:20:02 and 09:20:12, the lullaby ended between 09:24:50
        # and 09:25:00: both timers counted from the change, not the start.
        start = {"138": False, "240": 300, "241": True, "242": 0,
                 "243": True, "244": 300, "245": 300, "246": "stopping", "201": "stop"}
        lullaby = Replay(start)
        light = Replay(start, key="242", running=night_light_running, paused=lambda dps: False)
        steps = [
            ("09:13:46", {"138": True}), ("09:13:46", PLAY),
            ("09:13:59", {"242": 300}),
            ("09:14:50", {"138": False}), ("09:14:52", {"244": 600}),
            ("09:15:02", {"138": True}), ("09:15:02", {"245": 600}),
            ("09:20:02", {}),
            ("09:20:12", {"138": False, "242": 0}),
            ("09:24:50", {}),
            ("09:25:00", {"245": 0, "246": "stopping"}),
        ]
        for clock, changed in steps:
            lullaby.step(clock, changed)
            light.step(clock, changed)
            if clock == "09:20:02":
                assert at("09:20:02") - 10 <= light.countdown.ends_at <= at("09:20:12") + 10
            if clock == "09:24:50":
                assert at("09:24:50") - 10 <= lullaby.countdown.ends_at <= at("09:25:00") + 10
        assert lullaby.left("09:25:00") == 0 and light.left("09:25:00") == 0

    def test_the_night_light_timer_counts_like_the_lullaby(self):
        # The SCD923 and the SCD951 alike (the same data): 242 read 0 with the light off, 300 from the
        # first sample after it went on, and 0 with the light off at 5:00.
        r = Replay({"138": False, "240": 300, "241": True, "242": 0}, key="242",
                   running=night_light_running, paused=lambda dps: False)
        r.step("08:36:04", {"138": True}).step("08:36:14", {"242": 300})
        r.step("08:41:04")
        assert r.left("08:41:04") > 0                          # still on
        assert at("08:41:04") - 10 <= r.countdown.ends_at <= at("08:41:14") + 10
        r.step("08:41:14", {"138": False, "242": 0})
        assert r.left("08:41:14") == 0 and r.countdown.ends_at is None


class TestRestored:
    """The countdown saved before a Home Assistant restart."""

    def test_an_end_still_ahead_is_kept(self):
        c = Countdown.restored({"length": 1800, "ends_at": 1800.0}, now=900.0)
        assert (c.length, c.ends_at) == (1800, 1800.0)
        c.seen(1800, now=900.0, running=True)
        assert c.left(900.0) == 900

    def test_an_end_that_passed_while_down_is_dropped(self):
        # A new run of the same length then counts its whole length, not 0.
        c = Countdown.restored({"length": 5400, "ends_at": 1000.0}, now=2000.0)
        assert (c.length, c.ends_at) == (5400, None)
        c.seen(5400, now=2000.0, running=True)
        assert c.left(2000.0) == 5400

    def test_nothing_or_garbage_saved(self):
        for saved in ({}, {"length": None, "ends_at": None}, {"length": "1800", "ends_at": 5.0}, {"length": 1800}):
            c = Countdown.restored(saved, now=0.0)
            assert (c.length, c.ends_at) == (None, None), saved


@pytest.mark.skipif(home_assistant_installed(), reason="uses a stand-in for Home Assistant")
class TestTheSensor:
    """The entity around the countdown: restore, coordinator updates and its state."""

    class Coordinator:
        camera_name = "Nursery"
        display_name = "Nursery"
        device_info = None

        def __init__(self, data):
            self.data = data

    class Saved:
        def __init__(self, saved):
            self._saved = saved

        def as_dict(self):
            return self._saved

    def _sensor(self, monkeypatch, data, saved=None, now=1000.0, paused=None):
        sensor = load(monkeypatch, "sensor")
        clock = {"now": now}
        monkeypatch.setattr(sensor.time, "time", lambda: clock["now"])
        entity = sensor.AventTimeLeftSensor(
            self.Coordinator(data), "cam", "245", "lullaby_time_left", "mdi:timer-music-outline", lullaby_running,
            paused,
        )
        entity.hass = None
        entity.writes = 0
        entity.async_write_ha_state = lambda: setattr(entity, "writes", entity.writes + 1)
        entity.async_on_remove = lambda unsub: None

        async def last_extra_data():
            return None if saved is None else self.Saved(saved)

        entity.async_get_last_extra_data = last_extra_data
        ticks = []
        monkeypatch.setattr(
            sensor, "async_track_time_interval",
            lambda hass, action, interval: ticks.append((action, interval)) or (lambda: None),
        )
        asyncio.run(entity.async_added_to_hass())
        assert [interval for _, interval in ticks] == [sensor.COUNTDOWN_TICK]
        entity.tick = lambda: ticks[0][0](None)
        return entity, clock

    def test_a_run_counts_down_and_a_stop_ends_it(self, monkeypatch):
        entity, clock = self._sensor(monkeypatch, {"245": 1800, "246": "playing"})
        assert entity._attr_unique_id == "cam_lullaby_time_left"
        assert entity.native_value == 1800
        assert entity.extra_state_attributes == {"ends_at": "1970-01-01T00:46:40+00:00"}
        clock["now"] = 1600.0
        entity._handle_coordinator_update()              # the same length again keeps the end
        assert entity.native_value == 1200 and entity.writes == 1
        entity.coordinator.data = {"245": 1800, "246": "stopping"}
        entity._handle_coordinator_update()
        assert entity.native_value == 0 and entity.extra_state_attributes is None

    def test_the_end_comes_back_after_a_restart(self, monkeypatch):
        entity, clock = self._sensor(
            monkeypatch, {"245": 1800, "246": "playing"}, saved={"length": 1800, "ends_at": 1900.0}
        )
        assert entity.native_value == 900
        assert entity.extra_restore_state_data.as_dict() == {"length": 1800, "ends_at": 1900.0}

    def test_the_state_moves_on_the_tick_only_while_a_timer_runs(self, monkeypatch):
        entity, clock = self._sensor(monkeypatch, {"245": 1800, "246": "playing"})
        clock["now"] = 1030.0
        entity.tick()
        assert entity.writes == 1 and entity.native_value == 1770
        entity.coordinator.data = {"245": 1800, "246": "stopping"}
        entity._handle_coordinator_update()
        entity.tick()
        assert entity.writes == 2                        # the stop's own write, no tick after it

    def test_a_pause_keeps_the_end_and_the_tick(self, monkeypatch):
        entity, clock = self._sensor(monkeypatch, {"245": 300, "246": "playing", "201": "play"}, paused=lullaby_paused)
        clock["now"] = 1060.0
        entity.coordinator.data = {"245": 300, "246": "stopping", "201": "pause"}
        entity._handle_coordinator_update()
        assert entity.native_value == 240
        assert entity.extra_state_attributes == {"ends_at": "1970-01-01T00:21:40+00:00"}
        clock["now"] = 1090.0
        entity.tick()                                    # the monitor's timer runs on
        assert entity.native_value == 210 and entity.writes == 2
        entity.coordinator.data = {"245": 300, "246": "playing", "201": "play"}
        entity._handle_coordinator_update()
        assert entity.native_value == 210

    def test_the_end_comes_back_after_a_restart_while_paused(self, monkeypatch):
        entity, clock = self._sensor(
            monkeypatch, {"245": 300, "246": "stopping", "201": "pause"},
            saved={"length": 300, "ends_at": 1200.0}, paused=lullaby_paused,
        )
        assert entity.native_value == 200 and entity._countdown.paused
        clock["now"] = 1050.0
        entity.coordinator.data = {"245": 300, "246": "playing", "201": "play"}
        entity._handle_coordinator_update()              # resumed: the same end
        assert entity.native_value == 150
        assert entity.extra_state_attributes == {"ends_at": "1970-01-01T00:20:00+00:00"}

    def test_without_the_pause_check_a_pause_is_a_stop(self, monkeypatch):
        # The night light passes none: it has no pause.
        entity, _ = self._sensor(monkeypatch, {"245": 300, "246": "playing", "201": "play"})
        entity.coordinator.data = {"245": 300, "246": "stopping", "201": "pause"}
        entity._handle_coordinator_update()
        assert entity.native_value == 0

    def test_an_app_stop_shows_0_at_once(self, monkeypatch):
        entity, clock = self._sensor(monkeypatch, {"245": 1800, "246": "playing", "201": "play"}, paused=lullaby_paused)
        clock["now"] = 1060.0
        entity.coordinator.data = {"245": 1762, "246": "stopping", "201": "play"}
        entity._handle_coordinator_update()
        assert entity.native_value == 0 and entity.extra_state_attributes is None


def test_the_lullaby_sensor_gets_the_pause_check():
    # The setup line lost lullaby_paused once in a merge, and every test still
    # passed: a pause from Home Assistant then zeroed the countdown.
    source = " ".join((COMPONENT / "sensor.py").read_text(encoding="utf-8").split())
    assert '"lullaby_time_left", "mdi:timer-music-outline", lullaby_running, lullaby_paused)' in source
