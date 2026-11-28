"""The new-season rehearsal (scripts/dry_run_new_season.py) on made-up history,
and the announced line-up it relies on."""

import asyncio
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import dry_run_new_season as dry  # noqa: E402

from app.models.schemas import LockWindow  # noqa: E402
from app.services import entry_lists, features  # noqa: E402
from app.services.ingestion_client import QualiResult, RaceResult  # noqa: E402
from app.services.model import RaceModel  # noqa: E402

TEAMS = ["Red", "Blue", "Green", "Orange", "Silver", "Pink", "White", "Black", "Gold", "Teal"]
POINTS = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]


def history(seasons=(2025, 2026), rounds=6):
    """Twenty drivers in ten teams; team order fixed, so results are readable."""
    rng = random.Random(7)
    drivers = [("Driver {:02d}".format(i), TEAMS[i // 2]) for i in range(20)]
    results, quali = [], []
    for season in seasons:
        for rnd in range(1, rounds + 1):
            order = sorted(drivers, key=lambda d: TEAMS.index(d[1]) + rng.random() * 3)
            for pos, (driver, team) in enumerate(order, start=1):
                results.append(RaceResult(
                    season=season, round=rnd, circuit="c{}".format(rnd), driver=driver, team=team,
                    position=pos, points=POINTS[pos - 1] if pos <= 10 else 0, grid_position=pos,
                    classified_position=str(pos), status="Finished"))
                quali.append(QualiResult(season=season, round=rnd, driver=driver, team=team,
                                         position=pos, q1_seconds=80 + pos * 0.1))
    return results, quali


def test_the_announced_line_up_is_used_before_the_first_result():
    results, _ = history()
    line_up = {"Driver 00": "Blue", "Driver 02": "Red", "New Kid": "Teal"}
    snap = features.build_snapshot(results, season=2027, target_round=1,
                                   window=LockWindow.PRE_QUALI, entry_list=line_up)
    assert {d.driver: d.team for d in snap.drivers} == line_up
    # Without it, last season's final race is the line-up.
    fallback = features.build_snapshot(results, season=2027, target_round=1, window=LockWindow.PRE_QUALI)
    assert len(fallback.drivers) == 20 and "New Kid" not in {d.driver for d in fallback.drivers}
    # Once the season has a result, the announced line-up is not read.
    later = features.build_snapshot(results, season=2026, target_round=3,
                                    window=LockWindow.PRE_QUALI, entry_list=line_up)
    assert len(later.drivers) == 20


def test_entry_list_file(tmp_path):
    path = tmp_path / "e.json"
    assert entry_lists.load(2027, str(path)) is None
    path.write_text(json.dumps({"_comment": "x", "2027": {"A": "Red"}}))
    assert entry_lists.load(2027, str(path)) == {"A": "Red"}
    assert entry_lists.load(2028, str(path)) is None
    path.write_text("{not json")
    assert entry_lists.load(2027, str(path)) is None
    # The shipped file holds no line-up yet, so nothing changes until one is added.
    assert entry_lists.load(2027) is None


def test_the_rehearsal_passes_on_a_normal_winter():
    results, quali = history()
    model = RaceModel.load(runs=1500)
    report = asyncio.run(dry.rehearse(model, results, quali, [], 2027))
    failed = [c for c in report["checks"] if not c["ok"] and not c["soft"]]
    assert not failed, failed
    assert report["ok"]
    assert dry.ROOKIE in report["line_up"]
    names = {c["check"] for c in report["checks"]}
    assert "pre_quali: rookie is a cold start" in names
    assert any("carries the new team" in n for n in names)
    assert "post_quali: pole sitter in the top three" in names
    assert "Result: PASS" in dry.render(report)


def test_the_rehearsal_fails_when_a_driver_goes_missing():
    results, quali = history()
    model = RaceModel.load(runs=500)
    line_up, _ = dry.invented_line_up(results, 2027)
    # The grid is built from the line-up, so a driver on the line-up but not
    # forecast can only come from the pre-quali side: drop the file's entry.
    original = dry.invented_grid
    dry.invented_grid = lambda h, l, s: original(h, {k: v for k, v in l.items() if k != "Driver 05"}, s)
    try:
        report = asyncio.run(dry.rehearse(model, results, quali, [], 2027, line_up))
    finally:
        dry.invented_grid = original
    field = [c for c in report["checks"] if c["check"] == "post_quali: field"]
    assert field and not field[0]["ok"]
    assert not report["ok"]
