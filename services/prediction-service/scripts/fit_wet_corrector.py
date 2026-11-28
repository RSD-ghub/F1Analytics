#!/usr/bin/env python
"""Fit and gate the wet-race live corrector.

    # On the Mac, read-only: prints the gate, writes nothing
    python scripts/fit_wet_corrector.py --report ~/f1-reports/wet_corrector.json

    # Only if the gate says ENABLE and you want it on (restart prediction-service after)
    python scripts/fit_wet_corrector.py --write

The live network switches off in the wet because it was trained on dry races
and only five wet races were in its data. Lap positions now go back to 2014,
so there are enough wet races to try a separate correction, and this script
does it with the same care as the dry one:

* **Which races.** Every race in ``--seasons`` (default 2014-2025) where a car
  ran intermediates or wets. Samples are taken at every 5% of distance from
  the first wet lap on, the laps on which the corrector would serve.
* **No leakage of results.** Each season's strengths come from a race model
  fitted only on seasons before it (rolling, as ``backtest.py`` does). Circuit
  profiles are built from dry races only, so no wet result shapes them.
* **Small.** A linear correction, no hidden layer (``LiveNetwork(hidden=0)``),
  on the dry inputs plus "on a wet tyre now" and "share of the field on wet
  tyres". Its penalty is chosen by holding out one season at a time.
* **Gated on races it never saw.** Each season is held out in turn: the
  corrector is fitted on the others and scored on that season's wet races. It
  is enabled only if, per race, it beats the simulator alone on winner log
  loss plus podium log loss with a 95% bootstrap interval below zero.

``--write`` writes ``app/live_wet_corrector.json`` (fitted on every wet race)
with the verdict in ``enabled``; the live page and replays use it only when
``enabled`` is true. Without ``--write`` nothing is changed.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Sequence, Tuple

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("fit_wet_corrector")

L2_CANDIDATES = (10.0, 30.0, 100.0, 300.0, 1000.0)
RESAMPLES = 2000
#: Fewer held-out wet races than this and the gate refuses to enable anything.
MIN_RACES = 8


def wet_samples(race, model, profiles, params, prior_laps, runs) -> List:
    """The corrector's training rows for one wet race: every 5% from the first
    lap anyone was on a wet tyre."""
    from app.services import live_forecast
    from app.services.live_state import race_state
    from app.training import lap_profiles, live_backtest, live_network
    from backtest_live import TRAIN_FRACTIONS, live_sample

    profile = lap_profiles.profile_for(profiles, race.circuit)
    strengths = model.strengths(race.drivers)
    names = [d.driver for d in race.drivers]
    out, wet_so_far = [], False
    for lap in live_backtest.checkpoint_laps(race.total_laps, TRAIN_FRACTIONS):
        if lap < 1:
            continue
        state = race_state(names, race.laps, race.stops, race.messages, race.results,
                           upto=lap, total_laps=race.total_laps, profile=profile)
        wet_so_far = wet_so_far or state.wet
        if not wet_so_far:
            continue
        outcome = live_forecast.forecast(
            race.drivers, strengths, profile, params, state, seed=race.seed + lap,
            runs=runs, prior_laps=prior_laps,
            retirement_race_k=model.retirement_race_k,
            retirement_team_k=model.retirement_team_k)
        sample = live_sample(race, state, outcome, strengths, params, prior_laps, profile)
        pace, _ = live_forecast.posterior_pace(live_forecast.prior_pace(strengths, params),
                                               state, params.race_day_sd, prior_laps)
        positions, retired = outcome
        sample.x = live_network.wet_features(state, pace, positions.mean(axis=0),
                                             retired.mean(axis=0), profile)
        sample.race = race.key
        out.append(sample)
    return out


def per_race_gain(net, samples) -> Dict[Tuple[int, int], float]:
    """Corrector minus simulator alone, mean loss per race (negative = better)."""
    from app.training import live_network

    by_race = defaultdict(list)
    for s in samples:
        by_race[s.race].append(s)
    return {race: live_network.held_out_loss(net, rows) - live_network.held_out_loss(None, rows)
            for race, rows in by_race.items()}


def leave_one_season_out(samples, hidden: int = 0, candidates=L2_CANDIDATES):
    """Per-race gains with each season held out in turn, and the chosen
    penalty for each held-out season."""
    from app.training import live_network

    gains, chosen = {}, {}
    for held in sorted({s.group for s in samples}):
        train = [s for s in samples if s.group != held]
        test = [s for s in samples if s.group == held]
        if len({s.group for s in train}) < 2 or not test:
            continue
        l2, _, _ = live_network.choose_l2(train, candidates=candidates, hidden=hidden)
        chosen[held] = l2
        net = live_network.LiveNetwork(hidden=hidden, l2=l2).fit(train)
        gains.update(per_race_gain(net, test))
    return gains, chosen


def gate(gains: Sequence[float], resamples: int = RESAMPLES, seed: int = 0) -> dict:
    values = np.asarray(list(gains), float)
    if values.size < MIN_RACES:
        return {"races": int(values.size), "mean": None, "low": None, "high": None,
                "enabled": False, "reason": "fewer than {} held-out wet races".format(MIN_RACES)}
    rng = np.random.default_rng(seed)
    means = values[rng.integers(0, values.size, size=(resamples, values.size))].mean(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    enabled = bool(high < 0)
    return {"races": int(values.size), "mean": float(values.mean()), "low": float(low),
            "high": float(high), "enabled": enabled,
            "reason": "beats the simulator alone" if enabled else "not reliably better"}


async def load_everything(api_url, seasons, allow_incomplete):
    from app.services.ingestion_client import IngestionClient
    from app.training import corpus
    from train_model import TRAINING_FROM_SEASON, _load_practice

    client = IngestionClient(api_url)
    results, quali = await corpus.load(client, TRAINING_FROM_SEASON, max(seasons),
                                       require_complete=not allow_incomplete)
    practice = await _load_practice(client, TRAINING_FROM_SEASON, max(seasons))
    return client, results, quali, practice


def rolling_model(results, quali, practice, season):
    """A race model fitted only on seasons before ``season``."""
    from app.services.model import RaceModel, feature_names
    from app.training import dataset, plackett_luce, retirements

    observations = dataset.build_observations(
        results, target_season=season, with_grid=True, quali=quali, practice=practice)
    names = feature_names(with_grid=True)
    means, stds = dataset.standardise(observations, names)
    train = [o for o in observations if o.season < season]
    model = RaceModel(weights=plackett_luce.fit(train, names), means=means, stds=stds,
                      noise_scale=0.3)
    model.retirement_race_k, model.retirement_team_k, _ = retirements.fit(
        [r for r in results if r.season < season])
    return model


def main(argv=None) -> int:
    from app.services.lap_simulation import LapSimulationParameters
    from app.services.model import LAP_SIMULATION_PATH, WET_CORRECTOR_PATH
    from app.services.live_replay import REPLAY_PRIOR_LAPS
    from app.training import corpus, lap_profiles, live_network
    from backtest_live import load_races

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api-url", default="http://localhost:8001")
    parser.add_argument("--seasons", default="2014-2025")
    parser.add_argument("--runs", type=int, default=1000)
    parser.add_argument("--allow-incomplete", action="store_true")
    parser.add_argument("--report")
    parser.add_argument("--write", nargs="?", const=WET_CORRECTOR_PATH, default=None)
    args = parser.parse_args(argv)
    a, _, b = args.seasons.partition("-")
    seasons = list(range(int(a), int(b or a) + 1))

    with open(LAP_SIMULATION_PATH) as handle:
        params = LapSimulationParameters.from_dict(json.load(handle)["parameters"])
    client, results, quali, practice = asyncio.run(
        load_everything(args.api_url, seasons, args.allow_incomplete))

    samples, wet_races, dry_results = [], [], []
    by_season = {}
    for season in seasons:
        races = asyncio.run(load_races(client, results, quali, practice, [season]))
        by_season[season] = races
        wet_keys = {r.key for r in races if r.wet}
        dry_results += [r for r in results if r.season == season and (r.season, r.round) not in wet_keys]
        wet_races += [r for r in races if r.wet]
    logger.info("%s wet races in %s", len(wet_races), args.seasons)
    contexts = asyncio.run(corpus.load_race_contexts(client, dry_results))
    profiles = lap_profiles.build_profiles(contexts)
    params.overall_orderliness = profiles["overall"]["orderliness"]

    for season in seasons:
        season_wet = [r for r in by_season[season] if r.wet]
        if not season_wet:
            continue
        model = rolling_model(results, quali, practice, season)
        for race in season_wet:
            rows = wet_samples(race, model, profiles, params, REPLAY_PRIOR_LAPS, args.runs)
            logger.info("  %s-%s: %s wet checkpoints", race.key[0], race.key[1], len(rows))
            samples += rows

    gains, chosen = leave_one_season_out(samples)
    verdict = gate(gains.values())
    logger.info("\nheld out by season, corrector minus simulator per race: %s", verdict)
    logger.info("-> %s", "ENABLE" if verdict["enabled"] else "keep wet laps uncorrected")

    output = {"seasons": seasons, "wet_races": [list(r.key) for r in wet_races],
              "samples": len(samples), "per_race_gain": {"{}-{}".format(*k): v for k, v in gains.items()},
              "l2_by_held_out_season": {str(k): v for k, v in chosen.items()}, "gate": verdict}
    if args.report:
        with open(args.report, "w") as handle:
            json.dump(output, handle, indent=2)
    if args.write:
        if not samples:
            logger.error("no wet samples; nothing written")
            return 1
        l2, _, _ = live_network.choose_l2(samples, candidates=L2_CANDIDATES, hidden=0)
        net = live_network.LiveNetwork(hidden=0, l2=l2).fit(samples)
        artifact = {
            "version": live_network.WET_CORRECTOR_VERSION,
            "fitted_at": datetime.now(timezone.utc).isoformat(),
            "seasons": seasons, "races": len(wet_races), "l2": l2,
            "features": list(live_network.WET_FEATURES),
            "enabled": verdict["enabled"], "gate": verdict, "network": net.to_dict(),
        }
        with open(args.write, "w") as handle:
            json.dump(artifact, handle, sort_keys=True)
        logger.info("wrote %s (enabled=%s)", os.path.abspath(args.write), verdict["enabled"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
