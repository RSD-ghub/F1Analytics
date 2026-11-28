"""scripts/season_report.py on made-up scores. No services."""

import os
import sys

import httpx

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))

import season_report as sr  # noqa: E402


def score(round_number, window, win_grid, podium_grid=0.05, top=None, scored_at="2026-12-01", season=2026):
    def market(name, vs_grid):
        return {"market": name, "brier": 0.04, "baseline_brier": 0.05, "skill_vs_baseline": 0.2,
                "log_score": -2.0 if name == "win" else None, "drivers_scored": 20,
                "skill_vs_grid": vs_grid, "grid_baseline_brier": 0.045 if vs_grid is not None else None}
    return {"score_id": "s{}{}".format(round_number, window), "prediction_id": "p", "season": season,
            "round": round_number, "window": window, "model_version": "v4", "scored_at": scored_at,
            "data_complete": True, "top_pick_correct": top,
            "markets": [market("win", win_grid), market("podium", podium_grid), market("points", 0.01)]}


def test_bootstrap_interval_brackets_the_mean_and_is_deterministic():
    values = [0.1, -0.05, 0.2, 0.0, 0.15, 0.05]
    lo, hi = sr.bootstrap_interval(values)
    assert lo < sr.mean(values) < hi
    assert sr.bootstrap_interval(values) == (lo, hi)
    assert sr.bootstrap_interval([0.1]) is None


def test_a_model_that_beats_the_grid_is_kept():
    scores = [score(r, "post_quali", 0.05 + 0.01 * (r % 3), top=r % 2 == 0) for r in range(1, 23)]
    scores += [score(r, "pre_quali", None) for r in range(1, 23)]
    report = sr.build_report(2026, scores, {"predictions_pending": 1, "predictions_refused_late": 0})
    assert report["verdict"] == "KEEP"
    post = next(w for w in report["windows"] if w["window"] == "post_quali")
    assert post["forecasts"] == 22 and post["favourite_calls"] == 22
    assert post["markets"]["win"]["skill_vs_grid_ci90"][0] > 0
    # Pre-quali has no grid baseline, so it never triggers a retrain.
    pre = next(w for w in report["windows"] if w["window"] == "pre_quali")
    assert pre["markets"]["win"]["skill_vs_grid"] is None


def test_a_window_behind_the_grid_all_season_means_retrain():
    scores = [score(r, "final_grid", -0.08 - 0.01 * (r % 4)) for r in range(1, 23)]
    report = sr.build_report(2026, scores)
    assert report["verdict"] == "RETRAIN"
    assert any("final_grid win" in reason and "behind the grid" in reason for reason in report["reasons"])


def test_a_model_that_fades_means_retrain():
    scores = [score(r, "post_quali", 0.15 if r <= 11 else -0.02 + 0.005 * (r % 2)) for r in range(1, 23)]
    report = sr.build_report(2026, scores)
    assert report["verdict"] == "RETRAIN"
    assert any("second half" in reason for reason in report["reasons"])


def test_a_pre_quali_window_behind_the_grid_is_not_a_fault():
    scores = [score(r, "pre_quali", -0.2) for r in range(1, 23)]
    assert sr.build_report(2026, scores)["verdict"] == "KEEP"


def test_a_race_scored_twice_counts_once_and_other_seasons_are_ignored():
    scores = [score(5, "post_quali", 0.1, scored_at="2026-06-01"),
              score(5, "post_quali", -0.3, scored_at="2026-06-09"),
              score(5, "post_quali", 0.9, season=2025)]
    report = sr.build_report(2026, scores)
    assert report["forecasts_scored"] == 1
    assert report["windows"][0]["markets"]["win"]["skill_vs_grid"] == -0.3


def test_markdown_has_every_window_and_round():
    scores = [score(r, w, 0.05, top=True) for r in (1, 2, 3) for w in ("pre_quali", "post_quali")]
    text = sr.render_markdown(sr.build_report(2026, scores))
    assert "## pre_quali" in text and "## post_quali" in text
    assert "| 3 |" in text and "Verdict: KEEP" in text


def test_main_against_a_fake_scoring_service(monkeypatch, tmp_path, capsys):
    scores = [score(r, "post_quali", -0.1 - 0.01 * (r % 3)) for r in range(1, 23)]

    def handler(request):
        if request.url.path == "/scores":
            assert request.url.params["season"] == "2026"
            return httpx.Response(200, json=scores)
        return httpx.Response(200, json={"predictions_pending": 0, "model_versions": ["v4"]})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    out = tmp_path / "r.json"
    assert sr.main(["--json", str(out), "--md", str(tmp_path / "r.md")]) == 3
    assert "Verdict: RETRAIN" in capsys.readouterr().out
    assert out.exists() and (tmp_path / "r.md").exists()


def test_unreachable_service_exits_2(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("refused")

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    assert sr.main([]) == 2
