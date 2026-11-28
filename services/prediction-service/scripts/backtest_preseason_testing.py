#!/usr/bin/env python
"""Does pre-season testing tell us anything last season's results do not?

    # On the Mac: results from ingestion, testing laps from FastF1 (network)
    python scripts/backtest_preseason_testing.py --from-api --seasons 2019-2026 \
        --json ~/f1-reports/preseason_testing.json

Today the model skips testing (it is round 0 in the calendar) and starts each
season from last season's team form, widened. This measures, per season, how
well three team orderings predict the team order over the first ``--rounds``
races (default 3), by Spearman rank correlation:

* ``last_season`` - teams by average finish over last season (what the model
  carries in), team names joined across rebrands with ``team_lineage``;
* ``testing`` - teams by their best testing lap, as a gap to the fastest;
* ``blend`` - the average of the two ranks.

Pooled over seasons with a 90% bootstrap interval on testing-minus-last-season.
Verdict ``WORTH ADDING`` only when that interval is above zero; otherwise
``NOT WORTH IT``. It writes nothing but the report and needs ``fastf1``
(installed with ingestion-service) for the testing laps; ``--testing-json``
replays a saved set instead, so the run is repeatable without the network.
"""

import argparse
import json
import os
import random
import sys
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import team_lineage  # noqa: E402

SEED = 20261128
RESAMPLES = 2000


def ranks(values: Dict[str, float]) -> Dict[str, float]:
    """Average ranks, 1 = smallest value (best)."""
    ordered = sorted(values, key=lambda k: values[k])
    out: Dict[str, float] = {}
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and values[ordered[j + 1]] == values[ordered[i]]:
            j += 1
        for k in range(i, j + 1):
            out[ordered[k]] = (i + j) / 2.0 + 1
        i = j + 1
    return out


def spearman(a: Dict[str, float], b: Dict[str, float]) -> Optional[float]:
    keys = sorted(set(a) & set(b))
    if len(keys) < 3:
        return None
    ra, rb = ranks({k: a[k] for k in keys}), ranks({k: b[k] for k in keys})
    ma, mb = sum(ra.values()) / len(keys), sum(rb.values()) / len(keys)
    cov = sum((ra[k] - ma) * (rb[k] - mb) for k in keys)
    va = sum((ra[k] - ma) ** 2 for k in keys) ** 0.5
    vb = sum((rb[k] - mb) ** 2 for k in keys) ** 0.5
    return round(cov / (va * vb), 12) if va and vb else None


def team_average_finish(results: Iterable[dict], season: int,
                        rounds: Optional[Sequence[int]] = None) -> Dict[str, float]:
    """Average finishing position per team lineage over a season (or rounds)."""
    totals: Dict[str, List[int]] = {}
    for r in results:
        if int(r["season"]) != season or (rounds is not None and int(r["round"]) not in rounds):
            continue
        pos = int(r.get("position") or 999)
        if pos >= 999:
            continue
        totals.setdefault(team_lineage.lineage_of(r.get("team", "")), []).append(pos)
    return {team: sum(v) / len(v) for team, v in totals.items() if v}


def season_comparison(results: Sequence[dict], testing: Dict[str, float], season: int,
                      first_rounds: int = 3) -> Optional[dict]:
    """The three correlations for one season, or None when data is missing."""
    actual = team_average_finish(results, season, rounds=range(1, first_rounds + 1))
    prior = team_average_finish(results, season - 1)
    test = {team_lineage.lineage_of(t): gap for t, gap in testing.items()}
    if len(actual) < 3 or len(prior) < 3 or len(test) < 3:
        return None
    blend_keys = set(prior) & set(test)
    rp, rt = ranks({k: prior[k] for k in blend_keys}), ranks({k: test[k] for k in blend_keys})
    blend = {k: (rp[k] + rt[k]) / 2.0 for k in blend_keys}
    return {
        "season": season,
        "teams": len(set(actual) & blend_keys),
        "last_season": spearman(prior, actual),
        "testing": spearman(test, actual),
        "blend": spearman(blend, actual),
    }


def pooled(rows: Sequence[dict]) -> dict:
    rows = [r for r in rows if r and r["testing"] is not None and r["last_season"] is not None]
    if not rows:
        return {"seasons": 0, "verdict": "NOT ENOUGH DATA"}
    diffs = [r["testing"] - r["last_season"] for r in rows]
    blend_diffs = [r["blend"] - r["last_season"] for r in rows if r["blend"] is not None]
    rng = random.Random(SEED)

    def interval(values):
        if len(values) < 2:
            return None
        means = sorted(sum(values[rng.randrange(len(values))] for _ in values) / len(values)
                       for _ in range(RESAMPLES))
        return means[int(0.05 * RESAMPLES)], means[int(0.95 * RESAMPLES) - 1]

    ci, blend_ci = interval(diffs), interval(blend_diffs)
    worth = (ci and ci[0] > 0) or (blend_ci and blend_ci[0] > 0)
    return {
        "seasons": len(rows),
        "mean_last_season": sum(r["last_season"] for r in rows) / len(rows),
        "mean_testing": sum(r["testing"] for r in rows) / len(rows),
        "mean_blend": sum(r["blend"] for r in rows if r["blend"] is not None) / max(1, len(blend_diffs)),
        "testing_minus_last_ci90": ci,
        "blend_minus_last_ci90": blend_ci,
        "verdict": "WORTH ADDING" if worth else "NOT WORTH IT",
    }


def testing_gaps_from_fastf1(season: int) -> Dict[str, float]:
    """Each team's best testing lap across every test day, as % off the best."""
    import fastf1  # noqa: WPS433 - optional, installed with ingestion-service

    best: Dict[str, float] = {}
    for test_number in (1, 2):
        for day in (1, 2, 3, 4):
            try:
                session = fastf1.get_testing_session(season, test_number, day)
                session.load(laps=True, telemetry=False, weather=False, messages=False)
            except Exception:  # noqa: BLE001 - a missing day is normal
                continue
            laps = session.laps
            if laps is None or laps.empty:
                continue
            for team, group in laps.groupby("Team"):
                times = group["LapTime"].dropna()
                if times.empty:
                    continue
                seconds = times.min().total_seconds()
                if team not in best or seconds < best[team]:
                    best[team] = seconds
    if not best:
        return {}
    fastest = min(best.values())
    return {team: 100.0 * (t - fastest) / fastest for team, t in best.items()}


def parse_seasons(text: str) -> List[int]:
    if "-" in text:
        a, b = text.split("-", 1)
        return list(range(int(a), int(b) + 1))
    return [int(s) for s in text.split(",")]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--from-api", action="store_true")
    parser.add_argument("--api-url", default="http://localhost:8001")
    parser.add_argument("--seasons", default="2019-2026")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--testing-json", help="saved {season: {team: gap_pct}}; skips FastF1")
    parser.add_argument("--save-testing", help="write the testing gaps read from FastF1 here")
    parser.add_argument("--json")
    args = parser.parse_args(argv)
    if not args.from_api:
        parser.error("--from-api is required")
    import httpx

    seasons = parse_seasons(args.seasons)
    results: List[dict] = []
    for season in sorted(set(seasons) | {s - 1 for s in seasons}):
        resp = httpx.get(args.api_url + "/data/results", params={"season": season, "limit": 20000}, timeout=60)
        resp.raise_for_status()
        results += resp.json()
    if args.testing_json:
        with open(args.testing_json) as fh:
            testing = {int(k): v for k, v in json.load(fh).items()}
    else:
        testing = {s: testing_gaps_from_fastf1(s) for s in seasons}
        if args.save_testing:
            with open(args.save_testing, "w") as fh:
                json.dump(testing, fh, indent=2)
    rows = [season_comparison(results, testing.get(s, {}), s, args.rounds) for s in seasons]
    summary = pooled(rows)
    print("Season  teams  last season  testing  blend")
    for r in rows:
        if r:
            print("{:6}  {:5}  {:>11}  {:>7}  {:>5}".format(
                r["season"], r["teams"], *("–" if v is None else "{:+.2f}".format(v)
                                           for v in (r["last_season"], r["testing"], r["blend"]))))
    print()
    print(json.dumps(summary, indent=2))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"seasons": rows, "summary": summary}, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
