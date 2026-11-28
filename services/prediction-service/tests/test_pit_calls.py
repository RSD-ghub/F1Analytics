"""Live pit calls read off the simulator's own stop model."""

import numpy as np

from app.services import pit_calls
from app.services.live_state import RaceState

from tests.test_lap_simulation import PROFILE


def state(lap=14, ages=(14, 14, 3, 14), compounds=("MEDIUM", "MEDIUM", "HARD", "MEDIUM"),
          gaps=(0.0, 1.2, 6.0, 30.0), stops=(0, 0, 1, 0)):
    s = RaceState(["A", "B", "C", "D"], lap, 40)
    s.gaps = np.array(gaps, float)
    s.compound = list(compounds)
    s.tyre_age = np.array(ages, float)
    s.stops = np.array(stops)
    for i, c in enumerate(compounds):
        if c in ("SOFT", "MEDIUM", "HARD"):
            s.used[i, ["SOFT", "MEDIUM", "HARD"].index(c)] = True
    s.used[2, 1] = True  # C started on mediums
    return s


def test_cars_near_their_planned_stop_are_likely_to_stop_and_the_stopped_car_is_not():
    # The profile's one plan stops at 40% of 40 laps: lap 16.
    calls = {c["driver"]: c for c in pit_calls.pit_calls(state(), PROFILE, seed=1)}
    assert calls["A"]["chance"] > 0.5 and calls["A"]["must_stop"]
    assert calls["A"]["next_compound"] == "HARD"
    assert calls["C"]["chance"] < 0.05 and not calls["C"]["must_stop"]
    ordered = pit_calls.pit_calls(state(), PROFILE, seed=1)
    assert ordered[0]["chance"] >= ordered[-1]["chance"]


def test_a_close_car_on_old_tyres_threatens_the_undercut():
    profile = dict(PROFILE, tyres={c: {"offset": 0.0, "wear": 0.2, "races": 10}
                                   for c in ("SOFT", "MEDIUM", "HARD")})
    calls = {c["driver"]: c for c in pit_calls.pit_calls(state(), profile, seed=1)}
    # 14 laps at 0.2 s = 2.8 s, less 1 s warm-up: 1.8 s. B is 1.2 s behind A.
    assert calls["B"]["undercut_gain"] == 1.8
    assert calls["B"]["undercut_on"] == "A"
    # D is 24 s behind C: out of range.
    assert calls["D"]["undercut_on"] is None


def test_no_calls_on_the_grid_or_the_last_lap_and_retired_cars_left_out():
    assert pit_calls.pit_calls(state(lap=0), PROFILE) == []
    assert pit_calls.pit_calls(state(lap=39), PROFILE) == []
    s = state()
    s.retired[3] = True
    assert "D" not in {c["driver"] for c in pit_calls.pit_calls(s, PROFILE)}


def test_no_undercut_or_two_compound_rule_in_the_wet():
    s = state(compounds=("INTERMEDIATE",) * 4)
    s.used[:] = False
    for call in pit_calls.pit_calls(s, PROFILE, seed=1):
        assert not call["must_stop"] and call["undercut_on"] is None


def test_every_replayed_lap_carries_its_pit_calls():
    from tests.test_live_replay import build

    replay = build()
    assert "pit_calls" not in replay["frames"][0]
    lap10 = replay["frames"][10]["pit_calls"]
    assert {c["driver"] for c in lap10} == {c["driver"] for c in replay["frames"][10]["cars"]}
    assert replay["frames"][-1]["pit_calls"] == []
