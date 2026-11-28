"""scripts/backtest_preseason_testing.py arithmetic, no FastF1."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import backtest_preseason_testing as bt  # noqa: E402


def rows(season, order, rounds=(1, 2, 3)):
    return [{"season": season, "round": r, "team": t, "position": i + 1}
            for r in rounds for i, t in enumerate(order)]


def test_spearman_and_ranks():
    assert bt.ranks({"a": 1, "b": 1, "c": 3}) == {"a": 1.5, "b": 1.5, "c": 3}
    assert bt.spearman({"a": 1, "b": 2, "c": 3}, {"a": 10, "b": 20, "c": 30}) == 1.0
    assert bt.spearman({"a": 1, "b": 2, "c": 3}, {"a": 3, "b": 2, "c": 1}) == -1.0
    assert bt.spearman({"a": 1}, {"a": 1}) is None


def test_testing_that_saw_the_shake_up_wins():
    teams = ["Ferrari", "McLaren", "Williams", "Haas"]
    results = rows(2025, teams, rounds=range(1, 11)) + rows(2026, list(reversed(teams)))
    testing = {t: float(i) for i, t in enumerate(reversed(teams))}
    row = bt.season_comparison(results, testing, 2026)
    assert row["testing"] == 1.0 and row["last_season"] == -1.0
    summary = bt.pooled([row, dict(row, season=2027)])
    assert summary["verdict"] == "WORTH ADDING"


def test_no_gain_is_not_worth_it():
    teams = ["Ferrari", "McLaren", "Williams", "Haas"]
    results = rows(2025, teams, rounds=range(1, 11)) + rows(2026, teams)
    testing = {t: float(i) for i, t in enumerate(reversed(teams))}
    row = bt.season_comparison(results, testing, 2026)
    assert bt.pooled([row, row])["verdict"] == "NOT WORTH IT"
    assert bt.pooled([None])["verdict"] == "NOT ENOUGH DATA"


def test_parse_seasons():
    assert bt.parse_seasons("2019-2021") == [2019, 2020, 2021]
    assert bt.parse_seasons("2020,2024") == [2020, 2024]
