#!/usr/bin/env python
"""Rehearse next season's first forecast before it is real.

    # On the Mac, against ingestion (:8001): 2026 as history, a made-up 2027 R1
    python scripts/dry_run_new_season.py --from-api

    # With the real line-up once it is announced (also checks app/entry_lists.json)
    python scripts/dry_run_new_season.py --from-api --entry-list app/entry_lists.json

The new-season code paths (wider uncertainty, ratings pulled to average, the
entry list taken from somewhere other than this season's results) only run once
a year, and have never run end to end since the rebuild. This builds the
pre-quali and post-quali forecasts for round 1 of ``--season`` (default 2027)
through the same ``Predictor.build`` the service uses, with ingestion served by
a stand-in that holds the previous season and nothing of the new one. It writes
nothing and calls nothing but ingestion's read endpoints.

Without ``--entry-list`` it invents a line-up from the last race of the season
before: two drivers swap teams and a rookie replaces one driver, so the checks
see the cases a real winter brings. Checks:

* every driver on the entry list is forecast, and nobody else;
* win sums to 1, podium to 3 and points to 10, with no NaN;
* a rookie is a cold start and a driver who moved carries the new team;
* the pre-quali favourite is less sure than the last race's pre-quali
  favourite was (the new-season widening at work), reported not failed;
* the post-quali forecast places the grid's pole sitter in the top three.

Exit 0 when every check passes, 1 otherwise, 2 when ingestion is unreachable.
"""

import argparse
import asyncio
import json
import math
import os
import sys
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.models.schemas import LockWindow  # noqa: E402
from app.services import entry_lists  # noqa: E402
from app.services.ingestion_client import (  # noqa: E402
    CompletenessStatus,
    GridSlot,
    IngestionClient,
    IngestionUnavailable,
    PracticePace,
    QualiResult,
    RaceResult,
)
from app.services.model import RaceModel  # noqa: E402
from app.services.predictor import Predictor  # noqa: E402

ROOKIE = "Dry Run Rookie"


class SeasonStandIn:
    """Ingestion as it will look before the new season's first race."""

    def __init__(self, results, quali, practice, grid: Optional[List[GridSlot]] = None):
        self.results, self.quali, self.practice, self.grid_slots = results, quali, practice, grid or []

    async def season_results(self, season):
        return [r for r in self.results if r.season == season]

    async def season_qualifying(self, season):
        return [q for q in self.quali if q.season == season]

    async def season_practice(self, season):
        return [p for p in self.practice if p.season == season]

    async def grid(self, season, round_number):
        return [g for g in self.grid_slots if g.season == season and g.round == round_number]

    async def completeness(self, from_season, to_season, depth="full"):
        return CompletenessStatus(is_complete=True, open_gaps=[])


def invented_line_up(results: Sequence[RaceResult], season: int) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Last race's line-up with two drivers swapped and a rookie in.

    Returns (line_up, notes) where notes maps a driver to what changed.
    """
    last = max((r.round for r in results if r.season == season - 1), default=0)
    final = sorted((r for r in results if r.season == season - 1 and r.round == last),
                   key=lambda r: r.position)
    line_up = {r.driver: r.team for r in final}
    notes: Dict[str, str] = {}
    teams: List[str] = []
    for r in final:
        if r.team not in teams:
            teams.append(r.team)
    if len(teams) >= 2:
        a = next(r.driver for r in final if r.team == teams[0])
        b = next(r.driver for r in final if r.team == teams[1])
        line_up[a], line_up[b] = teams[1], teams[0]
        notes[a], notes[b] = "moved to " + teams[1], "moved to " + teams[0]
    if final:
        out = final[-1]
        team = line_up.pop(out.driver)
        line_up[ROOKIE] = team
        notes[ROOKIE] = "rookie at " + team
        notes[out.driver] = "left the sport"
    return line_up, notes


def invented_grid(results: Sequence[RaceResult], line_up: Dict[str, str], season: int) -> List[GridSlot]:
    """Round 1's grid in last season's championship order, rookie last."""
    points: Dict[str, float] = {}
    for r in results:
        if r.season == season - 1:
            points[r.driver] = points.get(r.driver, 0.0) + r.points
    order = sorted(line_up, key=lambda d: (-points.get(d, -1.0), d))
    return [GridSlot(season=season, round=1, driver=d, team=line_up[d], position=i + 1,
                     grid_position=i + 1, grid_source="official_provisional") for i, d in enumerate(order)]


def check(name: str, ok: bool, detail: str, results: List[dict], soft: bool = False) -> None:
    results.append({"check": name, "ok": bool(ok), "soft": soft, "detail": detail})


async def rehearse(model: RaceModel, history, quali, practice, season: int,
                   line_up: Optional[Dict[str, str]] = None) -> dict:
    notes: Dict[str, str] = {}
    if line_up is None:
        line_up, notes = invented_line_up(history, season)
    grid = invented_grid(history, line_up, season)
    client = SeasonStandIn(history, quali, practice, grid)
    predictor = Predictor(client=client, store=None, model=model)
    checks: List[dict] = []
    forecasts = {}

    original = entry_lists.load
    entry_lists.load = lambda s, path=None: dict(line_up) if s == season else original(s)
    try:
        for window in (LockWindow.PRE_QUALI, LockWindow.POST_QUALI):
            prediction, snapshot = await predictor.build(season, 1, window)
            forecasts[window.value] = (prediction, snapshot)
    finally:
        entry_lists.load = original

    for window, (prediction, snapshot) in forecasts.items():
        names = {p.driver for p in prediction.driver_probabilities}
        missing, extra = sorted(set(line_up) - names), sorted(names - set(line_up))
        check(window + ": field", not missing and not extra,
              "{} forecast; missing {}; not entered {}".format(len(names), missing or "none", extra or "none"),
              checks)
        for market, target in (("p_win", 1.0), ("p_podium", 3.0), ("p_points", 10.0)):
            values = [getattr(p, market) for p in prediction.driver_probabilities]
            if all(v is None for v in values):
                continue
            values = [v or 0.0 for v in values]
            bad = any(math.isnan(v) for v in values)
            total = sum(values)
            check("{}: {} sums to {:g}".format(window, market, target),
                  not bad and abs(total - min(target, len(values))) < 0.02,
                  "sum {:.3f}{}".format(total, ", NaN present" if bad else ""), checks)
        by_driver = {d.driver: d for d in snapshot.drivers}
        for driver, note in notes.items():
            feats = by_driver.get(driver)
            if note.startswith("rookie"):
                check(window + ": rookie is a cold start", bool(feats and feats.is_cold_start),
                      "{} cold start = {}".format(driver, feats.is_cold_start if feats else "absent"), checks)
            elif note.startswith("moved"):
                check(window + ": " + driver + " carries the new team",
                      bool(feats and feats.team == line_up[driver]),
                      "{} -> {}".format(driver, feats.team if feats else "absent"), checks)

    pre = forecasts["pre_quali"][0].driver_probabilities
    post = forecasts["post_quali"][0].driver_probabilities
    pre_top = max(pre, key=lambda p: p.p_podium or 0.0)
    # The same model on the last race of the season before, for comparison.
    last = max((r.round for r in history if r.season == season - 1), default=0)
    if last > 1:
        before = Predictor(client=SeasonStandIn(history, quali, practice), store=None, model=model)
        prior, _ = await before.build(season - 1, last, LockWindow.PRE_QUALI)
        prior_top = max(prior.driver_probabilities, key=lambda p: p.p_podium or 0.0)
        check("pre_quali: less sure than at the end of last season",
              (pre_top.p_podium or 0) <= (prior_top.p_podium or 0) + 1e-9,
              "round 1 favourite {} podium {:.2f}; last race {} podium {:.2f}".format(
                  pre_top.driver, pre_top.p_podium or 0, prior_top.driver, prior_top.p_podium or 0),
              checks, soft=True)
    pole = grid[0].driver if grid else None
    if pole and post and post[0].p_win is not None:
        ranked = [p.driver for p in sorted(post, key=lambda p: -(p.p_win or 0))]
        check("post_quali: pole sitter in the top three", pole in ranked[:3],
              "pole {} ranked {}".format(pole, ranked.index(pole) + 1 if pole in ranked else "absent"), checks)

    return {
        "season": season,
        "line_up": line_up,
        "changes": notes,
        "checks": checks,
        "favourites": {
            window: [{"driver": p.driver, "team": next((d.team for d in snap.drivers if d.driver == p.driver), ""),
                      "p_win": p.p_win, "p_podium": p.p_podium}
                     for p in sorted(pred.driver_probabilities, key=lambda p: -((p.p_win or 0) + (p.p_podium or 0)))[:6]]
            for window, (pred, snap) in forecasts.items()
        },
        "ok": all(c["ok"] for c in checks if not c["soft"]),
    }


def render(report: dict) -> str:
    lines = ["Dry run: {} round 1".format(report["season"]), ""]
    if report["changes"]:
        lines.append("Invented winter: " + "; ".join("{} {}".format(d, n) for d, n in report["changes"].items()))
        lines.append("")
    for c in report["checks"]:
        flag = "PASS" if c["ok"] else ("note" if c["soft"] else "FAIL")
        lines.append("  {:4}  {}  ({})".format(flag, c["check"], c["detail"]))
    for window, rows in report["favourites"].items():
        lines += ["", "  {} favourites:".format(window)]
        for r in rows:
            lines.append("    {:24} {:16} win {}  podium {}".format(
                r["driver"], r["team"][:16],
                "  –  " if r["p_win"] is None else "{:.3f}".format(r["p_win"]),
                "  –  " if r["p_podium"] is None else "{:.3f}".format(r["p_podium"])))
    lines += ["", "Result: " + ("PASS" if report["ok"] else "FAIL")]
    return "\n".join(lines)


async def from_api(url: str, season: int):
    client = IngestionClient(url)
    results, quali, practice = [], [], []
    for year in (season - 2, season - 1):
        results += await client.season_results(year)
        quali += await client.season_qualifying(year)
    return results, quali, practice


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--season", type=int, default=2027)
    parser.add_argument("--from-api", action="store_true", help="read history from ingestion-service")
    parser.add_argument("--api-url", default="http://localhost:8001")
    parser.add_argument("--entry-list", help="a JSON file shaped like app/entry_lists.json")
    parser.add_argument("--runs", type=int, default=4000, help="simulated races per forecast")
    parser.add_argument("--json", help="write the report here")
    args = parser.parse_args(argv)
    if not args.from_api:
        parser.error("--from-api is required (the history comes from ingestion-service)")
    try:
        history, quali, practice = asyncio.run(from_api(args.api_url, args.season))
    except IngestionUnavailable as exc:
        print("ingestion unreachable at {}: {}".format(args.api_url, exc), file=sys.stderr)
        return 2
    line_up = entry_lists.load(args.season, args.entry_list) if args.entry_list else None
    if args.entry_list and not line_up:
        print("no {} line-up in {}".format(args.season, args.entry_list), file=sys.stderr)
        return 1
    model = RaceModel.load(runs=args.runs)
    report = asyncio.run(rehearse(model, history, quali, practice, args.season, line_up))
    print(render(report))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(report, fh, indent=2, default=str)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
