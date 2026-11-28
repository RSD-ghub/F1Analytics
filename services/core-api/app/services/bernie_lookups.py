"""Bernie looks things up: lap times, past results at a circuit, head-to-heads.

Bernie answers only from the facts pack she is handed, and the pack is built
for the weekend: the forecast, qualifying, practice, rules, news and the
strategy plan. Questions like "how has Norris done here before?", "who wins
the Leclerc-Hamilton head-to-head this year?" or "what pace did Piastri have
on his second stint last race?" need data we hold but never put in the pack.

This module picks the look-ups a question needs from a fixed menu and runs
them against ingestion's read endpoints, so the answers arrive as facts like
everything else. The rule does not change: Bernie may reason from what is
looked up, never add to it. Three modes (``BERNIE_LOOKUPS``):

* ``rules`` (default): the look-ups are chosen by matching the question
  against the drivers in the season and a few phrases. No model call.
* ``model``: Bernie's model picks from the menu first (one extra call per
  turn, counted against nothing extra but costing a Tinker call); a reply
  that is not valid JSON naming known tools and drivers falls back to rules.
* ``off``: nothing looked up, as before.

Every look-up is bounded (at most two per turn, five seasons of history, one
race of laps) and failing ones are reported as a note, not raised.
"""

import json
import logging
import re
import statistics
import unicodedata
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

Get = Callable[..., Awaitable[Any]]

TOOLS = ("circuit_history", "head_to_head", "lap_times")
MAX_LOOKUPS = 2
HISTORY_SEASONS = 5

_HISTORY = re.compile(
    r"\b(history|before|previous|past|last year|years?|record|won here|win here|"
    r"at this (track|circuit|race)|here)\b", re.I)
_H2H = re.compile(r"\b(vs\.?|versus|against|head[- ]to[- ]head|h2h|beat|compare|"
                  r"better than|team-?mate)\b", re.I)
_LAPS = re.compile(r"\b(lap ?times?|laps?|fastest lap|pace|stints?|degradation|deg|"
                   r"tyre wear|tire wear)\b", re.I)

PLANNER_PROMPT = """Choose which look-ups would help answer this Formula 1 question.

Question: {question}

Menu (choose at most two; choose none if the question needs none):
- circuit_history: past results at this weekend's circuit. args: {{"drivers": [names]}} (optional)
- head_to_head: two drivers compared this season, races and qualifying. args: {{"drivers": [a, b]}}
- lap_times: one driver's laps in a finished race of this season. args: {{"driver": name, "round": number or null}}

Drivers this season: {drivers}

Reply with JSON only: {{"lookups": [{{"tool": "...", "args": {{...}}}}]}}"""


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c)).lower()


def mentioned_drivers(question: str, drivers: Sequence[str]) -> List[str]:
    """Drivers named in the question, by full name or surname, in order."""
    folded = _fold(question)
    found: List[Tuple[int, str]] = []
    for name in drivers:
        full = _fold(name)
        surname = full.split()[-1] if full.split() else full
        for needle in (full, surname):
            match = re.search(r"\b{}\b".format(re.escape(needle)), folded) if len(needle) > 2 else None
            if match:
                found.append((match.start(), name))
                break
    seen, out = set(), []
    for _, name in sorted(found):
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def plan_by_rules(question: str, drivers: Sequence[str]) -> List[Dict[str, Any]]:
    named = mentioned_drivers(question, drivers)
    plan: List[Dict[str, Any]] = []
    if len(named) >= 2 and (_H2H.search(question) or len(named) == 2):
        plan.append({"tool": "head_to_head", "args": {"drivers": named[:2]}})
    if _HISTORY.search(question):
        plan.append({"tool": "circuit_history", "args": {"drivers": named[:3]}})
    if _LAPS.search(question) and named:
        plan.append({"tool": "lap_times", "args": {"driver": named[0], "round": None}})
    return plan[:MAX_LOOKUPS]


def validate_plan(raw: Any, drivers: Sequence[str]) -> Optional[List[Dict[str, Any]]]:
    """The model's plan, kept only if every step is on the menu and every
    driver is one we know. None when the reply is unusable."""
    if not isinstance(raw, dict) or not isinstance(raw.get("lookups"), list):
        return None
    known = {_fold(d): d for d in drivers}
    out = []
    for step in raw["lookups"][:MAX_LOOKUPS]:
        if not isinstance(step, dict) or step.get("tool") not in TOOLS:
            return None
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        names = args.get("drivers") or ([args["driver"]] if args.get("driver") else [])
        resolved = []
        for name in names if isinstance(names, list) else []:
            match = known.get(_fold(str(name)))
            if match is None:
                return None
            resolved.append(match)
        if step["tool"] == "head_to_head" and len(resolved) != 2:
            return None
        if step["tool"] == "lap_times":
            if len(resolved) != 1:
                return None
            rnd = args.get("round")
            out.append({"tool": "lap_times", "args": {
                "driver": resolved[0], "round": int(rnd) if isinstance(rnd, (int, float)) else None}})
            continue
        out.append({"tool": step["tool"], "args": {"drivers": resolved}})
    return out


# ── The look-ups ─────────────────────────────────────────────────────────────


def _position(row: Dict[str, Any]) -> Optional[int]:
    classified = str(row.get("classified_position") or "")
    if classified and not classified.isdigit():
        return None
    pos = row.get("position")
    return int(pos) if isinstance(pos, (int, float)) and 1 <= pos < 999 else None


async def circuit_history(get: Get, season: int, round_number: int,
                          drivers: Sequence[str] = ()) -> Dict[str, Any]:
    calendar = await get("/forward/calendar/{}".format(season))
    weekend = next((w for w in calendar or [] if w.get("round") == round_number), None)
    circuit = (weekend or {}).get("circuit") or ""
    if not circuit:
        return {"note": "no circuit known for this round"}
    key = _fold(circuit)
    years = []
    for year in range(season - 1, season - 1 - HISTORY_SEASONS, -1):
        rows = await get("/data/results", {"season": year, "limit": 1000}) or []
        here = [r for r in rows if _fold(r.get("circuit") or "") == key]
        if not here:
            continue
        ordered = sorted((r for r in here if _position(r)), key=_position)
        entry = {"season": year, "podium": [r["driver"] for r in ordered[:3]]}
        for name in drivers:
            row = next((r for r in here if r.get("driver") == name), None)
            if row is not None:
                pos = _position(row)
                entry[name] = "P{}".format(pos) if pos else (row.get("status") or "not classified")
        years.append(entry)
    return {"circuit": circuit, "races": years} if years else {
        "circuit": circuit, "note": "no results at this circuit in the last {} seasons".format(HISTORY_SEASONS)}


async def head_to_head(get: Get, season: int, a: str, b: str) -> Dict[str, Any]:
    results = await get("/data/results", {"season": season, "limit": 2000}) or []
    quali = await get("/data/qualifying", {"season": season, "limit": 2000}) or []

    def tally(rows, place):
        by_round: Dict[int, Dict[str, int]] = {}
        for r in rows:
            if r.get("driver") in (a, b):
                p = place(r)
                if p:
                    by_round.setdefault(int(r["round"]), {})[r["driver"]] = p
        both = {k: v for k, v in by_round.items() if len(v) == 2}
        ahead = sum(1 for v in both.values() if v[a] < v[b])
        return {"rounds compared": len(both), a + " ahead": ahead, b + " ahead": len(both) - ahead}

    out = {"season": season, "races (both classified)": tally(results, _position),
           "qualifying": tally(quali, lambda r: r.get("position") if 0 < (r.get("position") or 999) < 999 else None)}
    points = {n: sum(float(r.get("points") or 0) for r in results if r.get("driver") == n) for n in (a, b)}
    out["points"] = points
    return out


async def lap_times(get: Get, season: int, round_number: int, driver: str,
                    race: Optional[int] = None) -> Dict[str, Any]:
    rounds = [race] if race else list(range(round_number, max(round_number - 3, 0), -1))
    for rnd in rounds:
        laps = await get("/data/laps", {"season": season, "round": rnd, "driver": driver, "limit": 120}) or []
        timed = [l for l in laps if (l.get("lap_time_seconds") or 0) > 0]
        if not timed:
            continue
        fastest = min(timed, key=lambda l: l["lap_time_seconds"])
        typical = statistics.median(l["lap_time_seconds"] for l in timed)
        clean = [l for l in timed if l["lap_time_seconds"] < typical * 1.07 and (l.get("lap") or 0) > 1]
        stints: Dict[int, List[Dict[str, Any]]] = {}
        for lap in clean:
            stints.setdefault(int(lap.get("stint") or 0), []).append(lap)
        return {
            "race": "{} round {}".format(season, rnd),
            "laps timed": len(timed),
            "fastest lap": "{:.3f}s on lap {}".format(fastest["lap_time_seconds"], fastest.get("lap")),
            "median clean lap": "{:.3f}s".format(statistics.median(l["lap_time_seconds"] for l in clean))
            if clean else None,
            "stints": [
                {"stint": number, "compound": (rows[0].get("compound") or "unknown").lower(),
                 "laps": "{}-{}".format(rows[0].get("lap"), rows[-1].get("lap")),
                 "median lap": "{:.3f}s".format(statistics.median(r["lap_time_seconds"] for r in rows))}
                for number, rows in sorted(stints.items()) if rows
            ],
        }
    return {"note": "no lap times held for {} in {} rounds {}".format(driver, season, rounds)}


async def run_plan(get: Get, plan: Sequence[Dict[str, Any]], season: int,
                   round_number: int) -> Dict[str, Any]:
    facts: Dict[str, Any] = {}
    for step in plan[:MAX_LOOKUPS]:
        tool, args = step["tool"], step.get("args") or {}
        try:
            if tool == "circuit_history":
                facts["looked up: past results at this circuit"] = await circuit_history(
                    get, season, round_number, args.get("drivers") or ())
            elif tool == "head_to_head":
                a, b = args["drivers"][:2]
                facts["looked up: {} v {} this season".format(a, b)] = await head_to_head(get, season, a, b)
            elif tool == "lap_times":
                facts["looked up: {} lap times".format(args["driver"])] = await lap_times(
                    get, season, round_number, args["driver"], args.get("round"))
        except Exception as exc:  # noqa: BLE001 - enrichment, never fatal
            logger.warning("bernie look-up %s failed: %s", tool, exc)
            facts["note on looking up {}".format(tool.replace("_", " "))] = (
                "This could not be looked up just now; say so if asked.")
    return facts


async def lookup_facts(get: Get, question: str, season: int, round_number: int,
                       mode: str = "rules", llm=None) -> Dict[str, Any]:
    """The look-ups this question needs, already run, as facts."""
    if mode == "off" or not (question or "").strip():
        return {}
    try:
        rows = await get("/data/results", {"season": season, "limit": 2000}) or []
        if not rows:
            rows = await get("/data/results", {"season": season - 1, "limit": 2000}) or []
    except Exception as exc:  # noqa: BLE001
        logger.warning("bernie look-ups: no driver list: %s", exc)
        return {}
    drivers = sorted({r["driver"] for r in rows if r.get("driver")})
    plan = None
    if mode == "model" and llm is not None and getattr(llm, "available", False):
        try:
            raw = await llm.complete_json(PLANNER_PROMPT.format(
                question=question, drivers=", ".join(drivers)), max_tokens=200)
            if isinstance(raw, str):
                raw = json.loads(raw)
            plan = validate_plan(raw, drivers)
        except Exception as exc:  # noqa: BLE001
            logger.info("bernie look-up planner failed, using rules: %s", exc)
    if plan is None:
        plan = plan_by_rules(question, drivers)
    return await run_plan(get, plan, season, round_number) if plan else {}
