"""Live pit calls: who is likely to stop next, and who is under undercut threat.

Read off the same stop model the live simulator races with
(``lap_simulation._remaining_strategies``): the strategies measured at this
circuit, picked up from the stint each car is in, with the two-compound rule
applied in the dry. For every running car that gives a chance of stopping in
the next ``horizon`` laps, so the call matches the forecast beside it.

The undercut check is the strategy engine's (``core-api``'s
``strategy_engine.undercut``) applied to the real race: a fresh tyre is worth
the old tyre's measured wear over its age, less the out-lap warm-up. A car
within that many seconds of the car ahead, and likely to stop soon, threatens
to undercut it.

Nothing here changes a forecast. It is shown beside one.
"""

from typing import Dict, List

import numpy as np

from app.services.lap_simulation import DRY, _remaining_strategies
from app.services.live_forecast import live_start
from app.services.live_state import RaceState

#: Laps ahead the "likely to stop" chance looks.
HORIZON = 3
#: Runs drawn to estimate it. The strategies only, no race simulated, so cheap.
RUNS = 2000
#: Seconds the out-lap gives back while the new tyre comes in, as the strategy
#: engine uses (core-api ``strategy.OUT_LAP_WARMUP_SECONDS``).
OUT_LAP_WARMUP_SECONDS = 1.0
#: A car this likely to stop in the window counts as a live undercut threat.
THREAT_CHANCE = 0.3


def tyre_cost(profile: Dict, compound: str, age: float) -> float:
    """Seconds a lap the tyre costs against a new medium, from the profile."""
    tyre = (profile.get("tyres") or {}).get(compound) or {}
    return float(tyre.get("offset", 0.0)) + float(tyre.get("wear", 0.05)) * float(age)


def pit_calls(state: RaceState, profile: Dict, seed: int = 0, horizon: int = HORIZON,
              runs: int = RUNS) -> List[Dict]:
    """One entry per running car, most likely to stop first.

    Each has ``chance`` (of a stop within ``horizon`` laps), ``must_stop`` (a
    dry race and only one compound used so far), ``next_compound`` (the tyre
    it most often goes onto), and ``undercut_on`` / ``undercut_gain``: the car
    ahead it could undercut when the gap is inside the gain.
    """
    n = len(state.drivers)
    if n == 0 or state.lap < 1 or state.lap >= state.total_laps - 1:
        return []
    start = live_start(state, np.zeros(n), np.zeros(n))
    rng = np.random.default_rng(seed)
    compounds, ends = _remaining_strategies(profile, rng, runs, start)
    # The current stint is slot 0 only before sorting; after it, the first
    # slot whose end is the soonest is the next stop.
    next_stop = ends[:, :, 0]
    order = state.running_order()
    index = {d: i for i, d in enumerate(state.drivers)}
    calls = []
    for place, driver in enumerate(order):
        i = index[driver]
        if state.retired[i]:
            continue
        stops_soon = next_stop[:, i] <= state.lap + horizon
        chance = float(stops_soon.mean())
        after = compounds[:, i, 1]
        valid = after[after >= 0]
        next_compound = DRY[int(np.bincount(valid).argmax())] if valid.size else None
        compound = state.compound[i] or "MEDIUM"
        must = (not state.wet) and int(state.used[i].sum()) < 2
        calls.append({
            "driver": driver,
            "position": place + 1,
            "compound": state.compound[i] or None,
            "tyre_age": int(state.tyre_age[i]),
            "stops": int(state.stops[i]),
            "chance": round(chance, 3),
            "must_stop": bool(must),
            "next_compound": next_compound,
            "undercut_on": None,
            "undercut_gain": None,
            "gap_ahead": None,
            "_cost": tyre_cost(profile, compound, state.tyre_age[i]),
            "_next_cost": tyre_cost(profile, next_compound or "MEDIUM", 0.0),
            "_gap": float(state.gaps[i]),
        })
    for ahead, me in zip(calls, calls[1:]):
        gap = me["_gap"] - ahead["_gap"]
        gain = me["_cost"] - me["_next_cost"] - OUT_LAP_WARMUP_SECONDS
        me["gap_ahead"] = round(gap, 1)
        if state.wet or gain <= 0:
            continue
        me["undercut_gain"] = round(gain, 1)
        if gap < gain and me["chance"] >= THREAT_CHANCE:
            me["undercut_on"] = ahead["driver"]
    for call in calls:
        for key in ("_cost", "_next_cost", "_gap"):
            call.pop(key)
    return sorted(calls, key=lambda c: (-c["chance"], c["position"]))
