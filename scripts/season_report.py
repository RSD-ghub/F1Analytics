#!/usr/bin/env python
"""The end-of-season scorecard: how every locked forecast did, and whether to
retrain before next season.

    python scripts/season_report.py                      # 2026, scoring on :8003
    python scripts/season_report.py --season 2026 --md ~/f1-reports/season-2026.md \
        --json ~/f1-reports/season-2026.json

Reads only. It asks scoring-service for every scored forecast of the season
(``/scores``) and the published record (``/track-record``), then reports:

* per window (pre-quali, post-quali, final grid, sprint): forecasts scored,
  Brier skill against the uniform baseline and against the grid-only baseline
  for each market, the win log score and how often the favourite won;
* a 90% bootstrap interval on the skill against the grid, resampling races, so
  "we beat the grid" is a claim with an error bar rather than an average;
* first half against second half of the season, to catch a model that started
  well and faded as the cars developed;
* each round's win and podium skill against the grid, so a bad weekend can be
  found and looked at;
* a verdict: ``RETRAIN`` when a window that knows the grid is reliably worse
  than the grid on any market, or reliably worse in the second half than in
  the first; ``KEEP`` otherwise. The verdict is advice. Retraining still goes
  through ``scripts/weekly_retrain.sh`` and its promotion gate.

Exit code 0 on KEEP, 3 on RETRAIN, 2 when scoring-service could not be reached.
"""

import argparse
import json
import random
import sys
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MARKETS = ("win", "podium", "points")
#: Windows placed on the grid. Only these have a grid baseline to lose to; a
#: pre-quali forecast that trails the grid is expected, not a fault.
GRID_WINDOWS = ("post_quali", "final_grid", "sprint")
WINDOW_ORDER = ("pre_quali", "post_quali", "final_grid", "sprint")

#: Fixed so the same scores always give the same interval and verdict.
BOOTSTRAP_SEED = 20261128
BOOTSTRAP_RESAMPLES = 2000
#: A 90% two-sided interval: a market is "reliably" behind when even its 95th
#: percentile is below zero.
LOWER_PCT, UPPER_PCT = 5.0, 95.0
#: Fewer races than this and an interval says nothing; the verdict ignores it.
MIN_RACES = 6


# ── Arithmetic ───────────────────────────────────────────────────────────────


def mean(values: Sequence[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        raise ValueError("no values")
    k = (len(sorted_values) - 1) * pct / 100.0
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


def bootstrap_interval(
    values: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> Optional[Tuple[float, float]]:
    """90% interval on the mean, resampling the values (one per race)."""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(
        sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples)
    )
    return percentile(means, LOWER_PCT), percentile(means, UPPER_PCT)


def difference_interval(
    first: Sequence[float],
    second: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> Optional[Tuple[float, float]]:
    """90% interval on mean(second) - mean(first), each half resampled apart."""
    if len(first) < 2 or len(second) < 2:
        return None
    rng = random.Random(seed)
    diffs = []
    for _ in range(resamples):
        a = sum(first[rng.randrange(len(first))] for _ in first) / len(first)
        b = sum(second[rng.randrange(len(second))] for _ in second) / len(second)
        diffs.append(b - a)
    diffs.sort()
    return percentile(diffs, LOWER_PCT), percentile(diffs, UPPER_PCT)


# ── Reading the scores ───────────────────────────────────────────────────────


def market_of(score: Dict[str, Any], market: str) -> Optional[Dict[str, Any]]:
    for entry in score.get("markets") or []:
        if entry.get("market") == market and (entry.get("drivers_scored") or 0) > 0:
            return entry
    return None


def latest_per_race(scores: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One score per (round, window): the most recently scored.

    A race re-reconciled after a correction is scored again under the same
    prediction; counting both would weight that race twice.
    """
    best: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for score in scores:
        key = (int(score["round"]), score["window"])
        if key not in best or str(score.get("scored_at", "")) > str(best[key].get("scored_at", "")):
            best[key] = score
    return [best[key] for key in sorted(best)]


def summarise_window(window: str, scores: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    scores = sorted(scores, key=lambda s: int(s["round"]))
    rounds = [int(s["round"]) for s in scores]
    half = (max(rounds) + min(rounds)) / 2.0 if rounds else 0
    out: Dict[str, Any] = {
        "window": window,
        "forecasts": len(scores),
        "rounds": rounds,
        "incomplete_data": sum(1 for s in scores if s.get("data_complete") is False),
        "model_versions": sorted({s.get("model_version") for s in scores if s.get("model_version")}),
        "markets": {},
    }
    for market in MARKETS:
        rows = [(int(s["round"]), market_of(s, market)) for s in scores]
        rows = [(r, m) for r, m in rows if m]
        if not rows:
            continue
        vs_grid = [(r, m["skill_vs_grid"]) for r, m in rows if m.get("skill_vs_grid") is not None]
        grid_values = [v for _, v in vs_grid]
        first = [v for r, v in vs_grid if r <= half]
        second = [v for r, v in vs_grid if r > half]
        out["markets"][market] = {
            "races": len(rows),
            "brier": mean([m["brier"] for _, m in rows]),
            "skill_vs_uniform": mean([m["skill_vs_baseline"] for _, m in rows]),
            "skill_vs_grid": mean(grid_values),
            "skill_vs_grid_ci90": bootstrap_interval(grid_values),
            "grid_races": len(grid_values),
            "first_half_vs_grid": mean(first),
            "second_half_vs_grid": mean(second),
            "second_minus_first_ci90": difference_interval(first, second),
        }
    logs = [m["log_score"] for s in scores for m in [market_of(s, "win")]
            if m and m.get("log_score") is not None]
    picks = [s["top_pick_correct"] for s in scores if s.get("top_pick_correct") is not None]
    out["win_log_score"] = mean(logs)
    out["favourite_won"] = mean([1.0 if p else 0.0 for p in picks])
    out["favourite_calls"] = len(picks)
    return out


def per_round(scores: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows: Dict[int, Dict[str, Any]] = {}
    for score in scores:
        row = rows.setdefault(int(score["round"]), {"round": int(score["round"]), "windows": {}})
        cells = {}
        for market in ("win", "podium"):
            m = market_of(score, market)
            cells[market] = None if not m else m.get("skill_vs_grid", m.get("skill_vs_baseline"))
            cells[market + "_vs"] = None if not m else (
                "grid" if m.get("skill_vs_grid") is not None else "uniform")
        cells["favourite_won"] = score.get("top_pick_correct")
        row["windows"][score["window"]] = cells
    return [rows[r] for r in sorted(rows)]


def verdict(windows: Sequence[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """RETRAIN or KEEP, with the reasons."""
    reasons: List[str] = []
    for summary in windows:
        window = summary["window"]
        for market, m in summary["markets"].items():
            ci = m.get("skill_vs_grid_ci90")
            if window in GRID_WINDOWS and ci and m["grid_races"] >= MIN_RACES and ci[1] < 0:
                reasons.append(
                    "{} {}: behind the grid baseline all season (skill {:+.3f}, 90% "
                    "interval {:+.3f} to {:+.3f})".format(window, market, m["skill_vs_grid"], ci[0], ci[1]))
            drift = m.get("second_minus_first_ci90")
            if drift and m["grid_races"] >= 2 * MIN_RACES and drift[1] < 0:
                reasons.append(
                    "{} {}: worse in the second half than the first ({:+.3f} to {:+.3f}, "
                    "90% interval on the change {:+.3f} to {:+.3f})".format(
                        window, market, m["first_half_vs_grid"], m["second_half_vs_grid"],
                        drift[0], drift[1]))
    return ("RETRAIN" if reasons else "KEEP"), reasons


def build_report(season: int, scores: Sequence[Dict[str, Any]],
                 record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    scores = latest_per_race(s for s in scores if int(s.get("season", season)) == season)
    by_window: Dict[str, List[Dict[str, Any]]] = {}
    for score in scores:
        by_window.setdefault(score["window"], []).append(score)
    order = [w for w in WINDOW_ORDER if w in by_window] + sorted(set(by_window) - set(WINDOW_ORDER))
    windows = [summarise_window(w, by_window[w]) for w in order]
    decision, reasons = verdict(windows)
    record = record or {}
    return {
        "season": season,
        "forecasts_scored": len(scores),
        "pending": record.get("predictions_pending"),
        "refused_late": record.get("predictions_refused_late"),
        "model_versions": record.get("model_versions") or sorted(
            {s.get("model_version") for s in scores if s.get("model_version")}),
        "windows": windows,
        "rounds": per_round(scores),
        "verdict": decision,
        "reasons": reasons,
    }


# ── Writing it out ───────────────────────────────────────────────────────────


def _f(value: Optional[float], signed: bool = True) -> str:
    if value is None:
        return "–"
    return ("{:+.3f}" if signed else "{:.3f}").format(value)


def _ci(ci: Optional[Sequence[float]]) -> str:
    return "–" if not ci else "{:+.3f} to {:+.3f}".format(ci[0], ci[1])


def render_markdown(report: Dict[str, Any]) -> str:
    lines = ["# {} season report".format(report["season"]), ""]
    lines.append("**Verdict: {}.**".format(report["verdict"]))
    for reason in report["reasons"]:
        lines.append("- " + reason)
    if not report["reasons"]:
        lines.append("No window that knows the grid is reliably behind it, and none faded "
                     "reliably over the season.")
    lines.append("")
    lines.append("{} forecasts scored; {} still pending; {} refused as late. Model versions: {}.".format(
        report["forecasts_scored"],
        "?" if report["pending"] is None else report["pending"],
        "?" if report["refused_late"] is None else report["refused_late"],
        ", ".join(report["model_versions"]) or "–"))
    lines.append("")
    lines.append("Skill is Brier skill: above zero beats the baseline, below zero loses to it. "
                 "The interval is 90%, resampling races.")
    for w in report["windows"]:
        lines += ["", "## {}".format(w["window"]), ""]
        lines.append("{} forecasts, rounds {}–{}. Favourite won {} of {} calls{}. Win log score {}.".format(
            w["forecasts"], min(w["rounds"]) if w["rounds"] else "–", max(w["rounds"]) if w["rounds"] else "–",
            int(round((w["favourite_won"] or 0) * w["favourite_calls"])), w["favourite_calls"],
            "" if not w["incomplete_data"] else "; {} placed on incomplete data".format(w["incomplete_data"]),
            _f(w["win_log_score"], signed=False)))
        lines += ["", "| Market | vs uniform | vs grid | 90% interval | 1st half | 2nd half |",
                  "|---|---|---|---|---|---|"]
        for market, m in w["markets"].items():
            lines.append("| {} | {} | {} | {} | {} | {} |".format(
                market, _f(m["skill_vs_uniform"]), _f(m["skill_vs_grid"]), _ci(m["skill_vs_grid_ci90"]),
                _f(m["first_half_vs_grid"]), _f(m["second_half_vs_grid"])))
    windows = [w["window"] for w in report["windows"]]
    lines += ["", "## Round by round (win / podium skill)", ""]
    lines.append("| Round | " + " | ".join(windows) + " |")
    lines.append("|---|" + "---|" * len(windows))
    for row in report["rounds"]:
        cells = []
        for window in windows:
            c = row["windows"].get(window)
            if not c:
                cells.append("–")
                continue
            mark = "" if c["favourite_won"] is None else (" ✓" if c["favourite_won"] else "")
            cells.append("{} / {}{}{}".format(_f(c["win"]), _f(c["podium"]),
                                              "" if c["win_vs"] != "uniform" else " (u)", mark))
        lines.append("| {} | {} |".format(row["round"], " | ".join(cells)))
    lines += ["", "(u) means against the uniform baseline: that window has no grid. "
              "✓ means the favourite won.", ""]
    return "\n".join(lines)


def fetch(base: str, season: int, timeout: float = 30.0):
    import httpx

    with httpx.Client(base_url=base, timeout=timeout) as client:
        scores = client.get("/scores", params={"season": season, "limit": 1000})
        scores.raise_for_status()
        record = client.get("/track-record", params={"season": season})
        record.raise_for_status()
        return scores.json(), record.json()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--scoring-url", default="http://localhost:8003")
    parser.add_argument("--md", help="write the markdown report here as well as printing it")
    parser.add_argument("--json", help="write the full report as JSON here")
    args = parser.parse_args(argv)
    try:
        scores, record = fetch(args.scoring_url, args.season)
    except Exception as exc:  # noqa: BLE001 - any failure to reach it is the same answer
        print("could not read scoring-service at {}: {}".format(args.scoring_url, exc), file=sys.stderr)
        return 2
    report = build_report(args.season, scores, record)
    text = render_markdown(report)
    print(text)
    if args.md:
        with open(args.md, "w") as fh:
            fh.write(text)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(report, fh, indent=2)
    return 3 if report["verdict"] == "RETRAIN" else 0


if __name__ == "__main__":
    sys.exit(main())
