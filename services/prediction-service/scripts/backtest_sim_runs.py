#!/usr/bin/env python
"""Do 10,000 simulated races per lap forecast any better than 300?

    # On the Mac, read-only (the 10,000-run pass takes a while)
    python scripts/backtest_sim_runs.py --runs 300,10000 --report ~/f1-reports/sim_runs.json

The live feed went from 300 to 10,000 simulated races per lap on 14 Nov. More
runs remove sampling noise (a 300-run chance moves 2-3 points between laps
from noise alone), but they cannot fix a biased simulator. This replays the
held-out seasons of ``backtest_live.py`` (same strength model, circuit
profiles and ``prior_laps``) once per run count and reports, at each
checkpoint:

* winner log loss and podium Brier for each run count;
* the paired difference, larger minus smaller, with a 95% interval over races;
* how far the two run counts' win chances are apart on average (pure noise).

Verdict ``MORE RUNS HELP`` when, at any checkpoint after the start, the larger
count is better on winner log loss or podium Brier with an interval below
zero; ``NO MEASURABLE GAIN`` otherwise. Seeds are the same for every count, so
the comparison is paired. Writes nothing but ``--report``.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from collections import defaultdict
from typing import Dict, List, Sequence

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("backtest_sim_runs")

MEASURES = ("winner_log_loss", "podium_brier")


def relabel(rows: Sequence[Dict], runs: int) -> List[Dict]:
    """The live rows of one pass, tagged with the run count."""
    return [dict(r, method="runs_{}".format(runs)) for r in rows if r["method"] == "live"]


def compare(rows: Sequence[Dict], small: int, large: int, checkpoints: Sequence[float]) -> Dict:
    from app.training import live_backtest

    a, b = "runs_{}".format(large), "runs_{}".format(small)
    out, helps = {}, False
    for checkpoint in checkpoints:
        entry = {}
        for measure in MEASURES:
            mean, (low, high), races = live_backtest.paired_difference(rows, a, b, checkpoint, measure)
            entry[measure] = {"mean": mean, "low": low, "high": high, "races": races}
            if checkpoint > 0 and races and high < 0:
                helps = True
        out["{:.2f}".format(checkpoint)] = entry
    return {"by_checkpoint": out, "verdict": "MORE RUNS HELP" if helps else "NO MEASURABLE GAIN"}


def noise(win_by_runs: Dict[int, Dict], small: int, large: int) -> float:
    """Mean absolute gap between the two counts' win chances, per driver-lap."""
    gaps = [float(np.abs(np.asarray(win_by_runs[small][k]) - np.asarray(win_by_runs[large][k])).mean())
            for k in win_by_runs[small] if k in win_by_runs[large]]
    return float(np.mean(gaps)) if gaps else float("nan")


def main(argv=None) -> int:
    from app.services import live_forecast
    from app.services.ingestion_client import IngestionClient
    from app.services.lap_simulation import LapSimulationParameters
    from app.services.live_replay import REPLAY_PRIOR_LAPS
    from app.services.live_state import race_state
    from app.services.model import LAP_SIMULATION_PATH, RaceModel, feature_names
    from app.training import corpus, dataset, lap_profiles, live_backtest, plackett_luce, retirements
    from backtest_live import load_races, run_all
    from train_model import TRAINING_FROM_SEASON, _load_practice

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api-url", default="http://localhost:8001")
    parser.add_argument("--test-seasons", default="2024,2025")
    parser.add_argument("--runs", default="300,10000")
    parser.add_argument("--prior-laps", type=float, default=REPLAY_PRIOR_LAPS)
    parser.add_argument("--allow-incomplete", action="store_true")
    parser.add_argument("--report")
    args = parser.parse_args(argv)
    counts = sorted(int(x) for x in args.runs.split(","))
    if len(counts) != 2:
        parser.error("--runs takes two counts, e.g. 300,10000")
    small, large = counts
    test_seasons = [int(s) for s in args.test_seasons.split(",")]
    first = min(test_seasons)

    with open(LAP_SIMULATION_PATH) as handle:
        params = LapSimulationParameters.from_dict(json.load(handle)["parameters"])
    client = IngestionClient(args.api_url)
    results, quali = asyncio.run(corpus.load(client, TRAINING_FROM_SEASON, max(test_seasons),
                                             require_complete=not args.allow_incomplete))
    practice = asyncio.run(_load_practice(client, TRAINING_FROM_SEASON, max(test_seasons)))
    observations = dataset.build_observations(results, target_season=max(test_seasons) + 1,
                                              with_grid=True, quali=quali, practice=practice)
    names = feature_names(with_grid=True)
    means, stds = dataset.standardise(observations, names)
    model = RaceModel(weights=plackett_luce.fit([o for o in observations if o.season < first], names),
                      means=means, stds=stds, noise_scale=0.3)
    model.retirement_race_k, model.retirement_team_k, _ = retirements.fit(
        [r for r in results if r.season < first])
    contexts = asyncio.run(corpus.load_race_contexts(client, [r for r in results if r.season < first]))
    profiles = lap_profiles.build_profiles(contexts)
    params.overall_orderliness = profiles["overall"]["orderliness"]
    races = asyncio.run(load_races(client, results, quali, practice, test_seasons))
    races = [r for r in races if not r.wet]
    logger.info("%s dry races in %s", len(races), test_seasons)

    rows: List[Dict] = []
    win_by_runs: Dict[int, Dict] = defaultdict(dict)
    for runs in counts:
        logger.info("replaying at %s runs per checkpoint", runs)
        rows += relabel(run_all(races, model, profiles, params, args.prior_laps, runs, 0.0), runs)
        for race in races:
            profile = lap_profiles.profile_for(profiles, race.circuit)
            strengths = model.strengths(race.drivers)
            drivers = [d.driver for d in race.drivers]
            for lap in live_backtest.checkpoint_laps(race.total_laps)[1:]:
                state = race_state(drivers, race.laps, race.stops, race.messages, race.results,
                                   upto=lap, total_laps=race.total_laps, profile=profile)
                positions, retired = live_forecast.forecast(
                    race.drivers, strengths, profile, params, state, seed=race.seed + lap,
                    runs=runs, prior_laps=args.prior_laps)
                win_by_runs[runs][(race.key, lap)] = ((positions == 1) & ~retired).mean(axis=0)

    result = compare(rows, small, large, live_backtest.CHECKPOINTS)
    result["mean_abs_win_gap"] = noise(win_by_runs, small, large)
    for checkpoint, entry in result["by_checkpoint"].items():
        logger.info("  %s  %s", checkpoint, "   ".join(
            "{} {:+.4f} [{:+.4f}, {:+.4f}]".format(m, v["mean"], v["low"], v["high"])
            for m, v in entry.items()))
    logger.info("mean |win chance gap| %s vs %s runs: %.4f", small, large, result["mean_abs_win_gap"])
    logger.info("-> %s", result["verdict"])
    if args.report:
        with open(args.report, "w") as handle:
            json.dump(result, handle, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
