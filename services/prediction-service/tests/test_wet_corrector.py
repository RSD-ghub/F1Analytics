"""The wet-race live corrector: its gate, its fit, and where it serves."""

import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import fit_wet_corrector as fit  # noqa: E402

from app.services import live_replay  # noqa: E402
from app.training.live_network import WET_FEATURES, LiveNetwork, Sample  # noqa: E402

from tests.test_live_forecast import scripted_race  # noqa: E402
from tests.test_live_replay import build  # noqa: E402


def zero_wet_corrector():
    net = LiveNetwork(hidden=0)
    k = net.inputs = len(WET_FEATURES)
    net.mean, net.std = np.zeros(k), np.ones(k)
    net.weights = np.zeros(2 * k)
    return net


def wet_laps(from_lap=1):
    return [lap.model_copy(update={"compound": "INTERMEDIATE"}) if lap.lap >= from_lap else lap
            for lap in scripted_race()]


def test_the_gate_needs_enough_races_and_a_clear_gain():
    assert not fit.gate([-0.5] * 3)["enabled"]
    assert fit.gate([-0.2, -0.3, -0.25, -0.1, -0.15, -0.2, -0.3, -0.22, -0.18])["enabled"]
    mixed = fit.gate([-0.3, 0.3, -0.2, 0.25, -0.1, 0.1, 0.05, -0.05, 0.0])
    assert not mixed["enabled"] and mixed["low"] < 0 < mixed["high"]


def test_leave_one_season_out_learns_a_real_wet_signal():
    """The simulator ignores who is on inters; the winner always is."""
    rng = np.random.default_rng(3)
    samples = []
    for season in (2016, 2018, 2020, 2021, 2023):
        for race in range(3):
            for checkpoint in range(4):
                n = 6
                x = rng.normal(size=(n, len(WET_FEATURES)))
                winner = int(rng.integers(n))
                x[:, -2] = 0.0
                x[winner, -2] = 1.0
                s = Sample(x, np.full(n, 1 / n), np.full(n, 0.5), np.ones(n, bool), winner,
                           np.isin(np.arange(n), [winner, (winner + 1) % n, (winner + 2) % n]).astype(float),
                           group=season)
                s.race = (season, race)
                samples.append(s)
    gains, chosen = fit.leave_one_season_out(samples, candidates=(1.0, 10.0))
    assert len(gains) == 15 and set(chosen) == {2016, 2018, 2020, 2021, 2023}
    assert fit.gate(gains.values())["enabled"]


def test_wet_laps_use_the_corrector_and_dry_laps_do_not():
    # Off without one, as today.
    plain = build(laps=wet_laps(), wet_corrector=None)
    assert not any(f["corrected"] for f in plain["frames"])
    wet = build(laps=wet_laps(from_lap=10), wet_corrector=zero_wet_corrector())
    corrected = [f["lap"] for f in wet["frames"] if f["corrected"]]
    assert corrected and min(corrected) == 10 and max(corrected) == 29
    for frame in wet["frames"]:
        # Chances are rounded to four places in a frame.
        assert abs(sum(c["win"] for c in frame["cars"]) - 1.0) < 1e-3
    dry = build(wet_corrector=zero_wet_corrector())
    assert not any(f["corrected"] for f in dry["frames"])


def test_no_artifact_means_no_corrector(tmp_path):
    assert live_replay.load_wet_corrector(str(tmp_path / "none.json")) == (None, None)
    path = tmp_path / "w.json"
    path.write_text(json.dumps({"enabled": False, "network": {}}))
    assert live_replay.load_wet_corrector(str(path))[0] is None
    path.write_text(json.dumps({"enabled": True, "network": zero_wet_corrector().to_dict()}))
    assert live_replay.load_wet_corrector(str(path))[0] is not None
    # The repo ships none, so serving is unchanged until one passes.
    assert live_replay.load_wet_corrector() == (None, None)


def test_sim_runs_comparison():
    import backtest_sim_runs as runs

    rows = []
    for race in range(12):
        for checkpoint in (0.0, 0.5):
            rows.append({"race": race, "checkpoint": checkpoint, "method": "live",
                         "winner_log_loss": 1.0, "podium_brier": 0.10})
    small = runs.relabel(rows, 300)
    better = [dict(r, winner_log_loss=r["winner_log_loss"] - (0.05 + 0.01 * (r["race"] % 3)))
              for r in runs.relabel(rows, 10000)]
    assert runs.compare(small + better, 300, 10000, (0.0, 0.5))["verdict"] == "MORE RUNS HELP"
    same = runs.relabel(rows, 10000)
    assert runs.compare(small + same, 300, 10000, (0.0, 0.5))["verdict"] == "NO MEASURABLE GAIN"
    assert abs(runs.noise({300: {"a": [0.5, 0.5]}, 10000: {"a": [0.4, 0.6]}}, 300, 10000) - 0.1) < 1e-12
