"""Bernie's look-ups: choosing them, validating the model's choice, running them."""

import asyncio

from app.services import bernie_lookups as bl

DRIVERS = ["Lando Norris", "Oscar Piastri", "Charles Leclerc", "Lewis Hamilton", "Sergio Pérez"]


def results(season, rnd, order, circuit="Albert Park"):
    return [{"season": season, "round": rnd, "driver": d, "circuit": circuit, "position": i + 1,
             "classified_position": str(i + 1), "points": max(0, 10 - 2 * i)} for i, d in enumerate(order)]


class FakeIngestion:
    def __init__(self):
        self.calls = []
        self.rows = {
            2026: results(2026, 1, DRIVERS) + results(2026, 2, ["Oscar Piastri", "Lando Norris"] + DRIVERS[2:], "Shanghai"),
            2025: results(2025, 1, ["Charles Leclerc", "Lando Norris", "Oscar Piastri"]),
            2024: results(2024, 3, ["Lewis Hamilton", "Charles Leclerc", "Lando Norris"], "Suzuka"),
        }

    async def get(self, path, params=None):
        self.calls.append((path, params))
        params = params or {}
        if path.startswith("/forward/calendar/"):
            return [{"round": 1, "circuit": "Albert Park"}, {"round": 2, "circuit": "Shanghai"}]
        if path == "/data/results":
            return self.rows.get(params["season"], [])
        if path == "/data/qualifying":
            return [{"round": 1, "driver": "Lando Norris", "position": 2},
                    {"round": 1, "driver": "Oscar Piastri", "position": 1},
                    {"round": 2, "driver": "Lando Norris", "position": 1},
                    {"round": 2, "driver": "Oscar Piastri", "position": 3}]
        if path == "/data/laps":
            if params["round"] != 2:
                return []
            return ([{"lap": 1, "lap_time_seconds": 99.0, "stint": 1, "compound": "MEDIUM"}]
                    + [{"lap": n, "lap_time_seconds": 92.0 + n * 0.01, "stint": 1, "compound": "MEDIUM"}
                       for n in range(2, 20)]
                    + [{"lap": 20, "lap_time_seconds": 115.0, "stint": 1, "compound": "MEDIUM"}]
                    + [{"lap": n, "lap_time_seconds": 91.0, "stint": 2, "compound": "HARD"} for n in range(21, 40)])
        return []


def test_drivers_are_found_by_surname_and_accents_do_not_matter():
    assert bl.mentioned_drivers("Can Piastri beat norris?", DRIVERS) == ["Oscar Piastri", "Lando Norris"]
    assert bl.mentioned_drivers("how is perez doing", DRIVERS) == ["Sergio Pérez"]
    assert bl.mentioned_drivers("who will win?", DRIVERS) == []


def test_rules_pick_the_right_look_ups():
    assert bl.plan_by_rules("Norris vs Piastri this year?", DRIVERS)[0]["tool"] == "head_to_head"
    plan = bl.plan_by_rules("How has Leclerc done here before?", DRIVERS)
    assert plan == [{"tool": "circuit_history", "args": {"drivers": ["Charles Leclerc"]}}]
    assert bl.plan_by_rules("What was Norris's pace on each stint?", DRIVERS)[0]["tool"] == "lap_times"
    assert bl.plan_by_rules("Will it rain?", DRIVERS) == []
    assert len(bl.plan_by_rules("Norris vs Piastri lap times here before", DRIVERS)) == bl.MAX_LOOKUPS


def test_the_models_plan_is_kept_only_when_it_names_known_tools_and_drivers():
    good = {"lookups": [{"tool": "head_to_head", "args": {"drivers": ["lando norris", "Oscar Piastri"]}}]}
    assert bl.validate_plan(good, DRIVERS) == [
        {"tool": "head_to_head", "args": {"drivers": ["Lando Norris", "Oscar Piastri"]}}]
    assert bl.validate_plan({"lookups": [{"tool": "rm -rf", "args": {}}]}, DRIVERS) is None
    assert bl.validate_plan({"lookups": [{"tool": "lap_times", "args": {"driver": "Max Invented"}}]}, DRIVERS) is None
    assert bl.validate_plan("nonsense", DRIVERS) is None
    assert bl.validate_plan({"lookups": []}, DRIVERS) == []


def test_circuit_history_head_to_head_and_lap_times():
    fake = FakeIngestion()
    facts = asyncio.run(bl.lookup_facts(fake.get, "How has Norris done here before?", 2026, 1))
    history = facts["looked up: past results at this circuit"]
    assert history["circuit"] == "Albert Park"
    assert history["races"][0] == {"season": 2025, "podium": ["Charles Leclerc", "Lando Norris", "Oscar Piastri"],
                                   "Lando Norris": "P2"}
    assert len(history["races"]) == 1  # 2024 was at another circuit

    h2h = asyncio.run(bl.lookup_facts(fake.get, "Norris v Piastri", 2026, 2))["looked up: Lando Norris v Oscar Piastri this season"]
    assert h2h["races (both classified)"] == {"rounds compared": 2, "Lando Norris ahead": 1, "Oscar Piastri ahead": 1}
    assert h2h["qualifying"]["Lando Norris ahead"] == 1

    laps = asyncio.run(bl.lookup_facts(fake.get, "Norris pace per stint", 2026, 3))["looked up: Lando Norris lap times"]
    assert laps["race"] == "2026 round 2"
    assert [s["compound"] for s in laps["stints"]] == ["medium", "hard"]
    assert laps["fastest lap"].startswith("91.000s")


def test_off_and_failures():
    fake = FakeIngestion()
    assert asyncio.run(bl.lookup_facts(fake.get, "Norris vs Piastri", 2026, 1, mode="off")) == {}
    assert fake.calls == []

    async def broken(path, params=None):
        if path == "/data/results":
            return results(2026, 1, DRIVERS)
        raise RuntimeError("down")
    facts = asyncio.run(bl.lookup_facts(broken, "Norris vs Piastri", 2026, 1))
    assert any(k.startswith("note on looking up") for k in facts)


def test_model_mode_uses_the_plan_and_falls_back_to_rules():
    class LLM:
        available = True

        def __init__(self, reply):
            self.reply = reply

        async def complete_json(self, prompt, system=None, max_tokens=1024):
            assert "Lando Norris" in prompt
            return self.reply

    fake = FakeIngestion()
    picked = {"lookups": [{"tool": "lap_times", "args": {"driver": "Lando Norris", "round": 2}}]}
    facts = asyncio.run(bl.lookup_facts(fake.get, "anything", 2026, 3, mode="model", llm=LLM(picked)))
    assert "looked up: Lando Norris lap times" in facts
    facts = asyncio.run(bl.lookup_facts(fake.get, "Norris vs Piastri", 2026, 2, mode="model", llm=LLM("junk")))
    assert "looked up: Lando Norris v Oscar Piastri this season" in facts
