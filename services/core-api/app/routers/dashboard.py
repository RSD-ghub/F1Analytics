"""BFF routes — one request per page, not one per panel.

The browser talks only to this service, so these endpoints exist to collapse
what would otherwise be four or five round trips into one. Each aggregates
across the internal services using ``gather_optional``, so a downstream outage
costs the panel that depends on it rather than the whole page, and the response
names what is missing instead of quietly omitting it.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.models.schemas import HealthSummary, SystemStatus
from app.routers.blog import WINDOW_PREFERENCE, race_scores
from app.services import rate_limit as rl
from app.services import weather
from app.services.downstream import DownstreamUnavailable, ServiceClient, gather_optional
from f1_common import streams

logger = logging.getLogger(__name__)

router = APIRouter(tags=["dashboard"])


class Unavailable(BaseModel):
    """Named gaps in an aggregated response.

    Rendering a page with a silently missing panel is worse than saying which
    one is missing — the reader cannot tell the difference between "no data"
    and "broken".
    """

    panels: List[str] = Field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.panels)


class NextRaceView(BaseModel):
    weekend: Optional[Dict[str, Any]] = None
    predictions: List[Dict[str, Any]] = Field(default_factory=list)
    #: The sprint's forecast on a sprint weekend. Its own field rather than
    #: mixed into ``predictions``: it is about a different race, scored
    #: against a different result, and a reader of either list should never
    #: have to check which race each row is for.
    sprint_predictions: List[Dict[str, Any]] = Field(default_factory=list)
    qualifying_freshness: Optional[Dict[str, Any]] = None
    #: The track itself: shape, corners, and what our corpus knows about it.
    #: Optional on purpose — a circuit whose geometry was never derived still
    #: has a race history worth showing, and a brand-new venue has neither.
    circuit: Optional[Dict[str, Any]] = None
    #: The neural model's simulated races on the confirmed grid. Carries its
    #: own ``status``, so "the grid is not confirmed yet" is shown as such
    #: rather than as a missing panel.
    simulation: Optional[Dict[str, Any]] = None
    #: Race-window rain forecast. ``None`` until the race is inside the
    #: forecast horizon (or when the circuit has no location). Shown to
    #: readers only: the forecast model does not use weather.
    weather: Optional[Dict[str, Any]] = None
    unavailable: Unavailable = Field(default_factory=Unavailable)


class TrackRecordView(BaseModel):
    record: Optional[Dict[str, Any]] = None
    recent_scores: List[Dict[str, Any]] = Field(default_factory=list)
    unavailable: Unavailable = Field(default_factory=Unavailable)


def _clients(settings: Settings):
    return {
        "ingestion": ServiceClient("ingestion", settings.ingestion_service_url,
                                   settings.downstream_timeout_seconds),
        "prediction": ServiceClient("prediction", settings.prediction_service_url,
                                    settings.downstream_timeout_seconds),
        "scoring": ServiceClient("scoring", settings.scoring_service_url,
                                 settings.downstream_timeout_seconds),
    }


@router.get("/status", response_model=SystemStatus)
async def status(settings: Settings = Depends(get_settings)) -> SystemStatus:
    """Which internal services are reachable. Never 503s — that is the point."""
    clients = _clients(settings)
    checks = await gather_optional(
        **{name: client.healthy() for name, client in clients.items()}
    )
    services = [
        HealthSummary(
            service=name,
            reachable=bool(checks.get(name)),
            detail="" if checks.get(name) else "unreachable",
        )
        for name in clients
    ]
    return SystemStatus(
        services=services, all_reachable=all(s.reachable for s in services)
    )


async def _with_character(clients, circuit):
    """Attach the model's archetype to a circuit from ingestion.

    Two services on purpose: ingestion owns the track's shape and its race
    record because it owns the data they come from, and prediction owns the
    label because the label is a modelling artifact. Merged here so a page
    makes one request — and merged loosely, so a circuit the artifact has
    never heard of keeps its map and its stats.
    """
    if not circuit or not circuit.get("circuit"):
        return circuit
    character = await gather_optional(
        character=clients["prediction"].get(
            "/circuits/{}".format(quote(circuit["circuit"], safe=""))
        )
    )
    return dict(circuit, character=character.get("character"))


@router.get("/circuit/{season}/{round_number}", response_model=Dict[str, Any])
async def circuit(
    season: int,
    round_number: int,
    settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    """Any round's circuit. Public, like the rest of the weekend record."""
    clients = _clients(settings)
    fetched = await gather_optional(
        circuit=clients["ingestion"].get(
            "/circuits/{}/{}".format(season, round_number)
        )
    )
    found = fetched.get("circuit")
    if not found:
        raise HTTPException(status_code=404, detail="no circuit for that round")
    return await _with_character(clients, found)


@router.get("/next-race", response_model=NextRaceView)
async def next_race(settings: Settings = Depends(get_settings)) -> NextRaceView:
    """The upcoming weekend, with whatever forecasts are already locked."""
    clients = _clients(settings)

    upcoming = await gather_optional(weekend=clients["ingestion"].get("/forward/next"))
    weekend = upcoming.get("weekend")
    if not weekend:
        return NextRaceView(unavailable=Unavailable(panels=["weekend"]))

    season, round_number = weekend["season"], weekend["round"]
    calls = dict(
        predictions=clients["prediction"].get(
            "/predictions/{}/{}".format(season, round_number)
        ),
        freshness=clients["ingestion"].get(
            "/forward/qualifying-freshness/{}/{}".format(season, round_number)
        ),
        circuit=clients["ingestion"].get(
            "/circuits/{}/{}".format(season, round_number)
        ),
        simulation=clients["prediction"].get(
            "/predictions/{}/{}/simulation".format(season, round_number),
            _simulation_params(weekend),
        ),
    )
    if weekend.get("is_sprint_weekend"):
        calls["sprint"] = clients["prediction"].get(
            "/predictions/{}/{}".format(season, round_number), {"event": "sprint"}
        )
    fetched = await gather_optional(**calls)

    circuit = await _with_character(clients, fetched.get("circuit"))
    forecast = await weather.race_forecast(
        circuit, weekend.get("race_start_utc"),
        url=settings.weather_forecast_url,
        timeout=settings.weather_timeout_seconds,
    )

    return NextRaceView(
        weekend=weekend,
        predictions=fetched.get("predictions") or [],
        sprint_predictions=fetched.get("sprint") or [],
        qualifying_freshness=fetched.get("freshness"),
        circuit=circuit,
        simulation=fetched.get("simulation"),
        weather=forecast,
        unavailable=Unavailable(panels=fetched["_unavailable"]),
    )


def limit_heavy(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """429 once one address has asked for too many replays or simulations.

    Counted per request rather than per new combination: core-api cannot see
    whether prediction-service has the answer cached, and a page asks once, so
    the budget is far above what reading the site uses.
    """
    if settings.heavy_requests_per_window <= 0:
        return
    key = "heavy:" + rl.client_address(request, settings.trust_forwarded_for)
    limit = rl.Limit(settings.heavy_requests_per_window, settings.heavy_window_seconds)
    rl.limiter.check({key: limit})
    rl.limiter.hit(key)


def _simulation_params(weekend: Dict[str, Any]) -> Dict[str, str]:
    """The weekend's circuit and name, so prediction-service builds the same
    circuit features the final-grid lock does without looking them up again."""
    return {
        key: weekend[key] for key in ("circuit", "race_name") if weekend.get(key)
    }


@router.get("/race-simulation/{season}/{round_number}", dependencies=[Depends(limit_heavy)])
async def race_simulation(
    season: int,
    round_number: int,
    circuit: str = Query(""),
    race_name: str = Query(""),
    settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    """Any round's simulation. Passes through, like the championship."""
    clients = _clients(settings)
    return await clients["prediction"].get(
        "/predictions/{}/{}/simulation".format(season, round_number),
        _simulation_params({"circuit": circuit, "race_name": race_name}),
    )


@router.get("/live-replay/{season}/{round_number}", dependencies=[Depends(limit_heavy)])
async def live_replay(
    season: int,
    round_number: int,
    circuit: str = Query(""),
    runs: int = Query(300, ge=50, le=2000),
    step: int = Query(1, ge=1, le=10),
    settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    """A finished race forecast again lap by lap (the Live page's replay).
    Passes through with a longer timeout: the first request builds it."""
    client = ServiceClient("prediction", settings.prediction_service_url,
                           settings.live_replay_timeout_seconds)
    params: Dict[str, Any] = {"runs": runs, "step": step}
    if circuit:
        params["circuit"] = circuit
    return await client.get(
        "/live/{}/{}/replay".format(season, round_number), params)


#: Seconds between polls of prediction-service by one live stream. Its own
#: tracker polls the feed every 3 s and a lap takes 70-110 s.
LIVE_STREAM_POLL = 3.0
#: A stream sends a comment this often so proxies keep it open, seconds.
LIVE_STREAM_HEARTBEAT = 15.0
#: With Redis: longest one wait on the frames stream, and how often the race's
#: state is fetched again regardless, seconds.
LIVE_STREAM_BLOCK = 10.0
LIVE_STREAM_REFRESH = 15.0
#: Longest one stream stays open, seconds; EventSource reconnects by itself.
LIVE_STREAM_MAX = 4 * 60 * 60


@router.get("/live/now")
async def live_now(
    since: int = Query(-1, ge=-1, le=200),
    settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    """The race the live feed is following, as frames after lap ``since``."""
    clients = _clients(settings)
    return await clients["prediction"].get("/live/now", {"since": since})


@router.get("/live/stream")
async def live_stream(
    request: Request,
    since: int = Query(-1, ge=-1, le=200),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    """The live race as server-sent events.

    * ``race`` — the race and its state (``live_now`` without frames), sent
      first and whenever it changes;
    * ``frame`` — one lap's forecast, in lap order, the moment it exists;
    * ``unavailable`` ``{"message"}`` — prediction-service did not answer;
      the stream keeps trying.

    With ``REDIS_URL`` set, frames come from the race's Redis stream the
    moment the tracker adds them, and prediction-service is asked only every
    ``LIVE_STREAM_REFRESH`` seconds for the race's state. Without Redis, or
    when it fails, the stream polls prediction-service every
    ``LIVE_STREAM_POLL`` seconds.

    A reconnecting browser sends ``Last-Event-ID`` (the last lap it got), so
    it resumes where it was instead of receiving the race again.
    """
    clients = _clients(settings)
    last = request.headers.get("last-event-id")
    if last is not None and last.lstrip("-").isdigit():
        since = max(since, int(last))

    async def events() -> AsyncIterator[str]:
        nonlocal since
        loop = asyncio.get_running_loop()
        opened = beat = loop.time()
        refreshed = -float("inf")
        race = None
        stream_key, after = None, None
        while loop.time() - opened < LIVE_STREAM_MAX:
            if await request.is_disconnected():
                return
            # The race's state, and any frames the stream did not carry.
            if (not streams.enabled() or stream_key is None
                    or loop.time() - refreshed >= LIVE_STREAM_REFRESH):
                refreshed = loop.time()
                try:
                    now = await clients["prediction"].get("/live/now", {"since": since})
                except DownstreamUnavailable as exc:
                    yield _sse_event("unavailable", {"message": str(exc)})
                    now = None
                if now is not None:
                    frames = now.pop("frames", [])
                    if now != race:
                        race = now
                        yield _sse_event("race", now)
                        key = (streams.frames_stream(now["season"], now["round"])
                               if now.get("season") and now.get("round") else None)
                        if key != stream_key:
                            stream_key, after = key, None
                    for frame in frames:
                        since = max(since, int(frame.get("lap", since)))
                        yield _sse_event("frame", frame, event_id=since)
                    if frames:
                        beat = loop.time()
            # With Redis: wait on the race's frames stream and pass frames on
            # the moment the tracker adds them.
            waited = False
            if streams.enabled() and stream_key:
                try:
                    if after is None:
                        after = await streams.last_id(stream_key)
                    entries = await streams.read_after(
                        stream_key, after, block_ms=int(LIVE_STREAM_BLOCK * 1000))
                    waited = True
                    for entry_id, frame in entries:
                        after = entry_id
                        lap = int(frame.get("lap", -1))
                        if lap > since:
                            since = lap
                            frame.pop("run", None)
                            yield _sse_event("frame", frame, event_id=since)
                            beat = loop.time()
                except streams.StreamsUnavailable:
                    waited = False
            if loop.time() - beat > LIVE_STREAM_HEARTBEAT:
                beat = loop.time()
                yield ": keep-alive\n\n"
            if not waited:
                await asyncio.sleep(LIVE_STREAM_POLL)

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse_event(event: str, data: Dict[str, Any], event_id: Optional[int] = None) -> str:
    head = "id: {}\n".format(event_id) if event_id is not None else ""
    return "{}event: {}\ndata: {}\n\n".format(head, event, json.dumps(data, default=str))


class LastRaceView(BaseModel):
    """The race that just happened, and how the forecast held up.

    The front page spends most of the week between races. Without this it
    showed a circuit and "no forecast locked yet" for five days out of seven,
    while the thing the product actually claims — that it publishes first and
    is scored afterwards — had just been demonstrated and was nowhere on the
    page.
    """

    season: int
    round: int
    race_name: str = ""
    winner: str = ""
    winner_team: str = ""
    podium: List[Dict[str, Any]] = Field(default_factory=list)
    #: What the best-informed forecast said about the driver who actually won.
    called_winner: Optional[str] = None
    called_winner_probability: Optional[float] = None
    winner_probability: Optional[float] = None
    window: str = ""
    markets: List[Dict[str, Any]] = Field(default_factory=list)


class Backdrop(BaseModel):
    """What sits behind the page, and who it belongs to."""

    kind: str = "circuits"
    race_name: str = ""
    circuit: str = ""
    images: List[Dict[str, Any]] = Field(default_factory=list)
    outlines: List[Dict[str, Any]] = Field(default_factory=list)


@router.get("/backdrop", response_model=Backdrop)
async def backdrop(settings: Settings = Depends(get_settings)) -> Backdrop:
    """Photographs of the venue the next race is at.

    Keyed off the upcoming weekend rather than chosen at random, so the
    backdrop is about something: it shows where they are racing next, and
    rolls over on its own when that race is done and the next one becomes
    upcoming. Nothing schedules that — it follows from asking which race is
    next on every load.

    Falls back to circuit outlines, which are ours and always available. A
    venue with no freely licensed photograph on Commons is common enough —
    several circuits have none — and is not a failure.

    Decoration throughout, so every step degrades rather than raising.
    """
    clients = _clients(settings)
    upcoming = await gather_optional(weekend=clients["ingestion"].get("/forward/next"))
    weekend = upcoming.get("weekend") or {}

    images: List[Dict[str, Any]] = []
    if weekend.get("season") and weekend.get("round"):
        found = await gather_optional(
            circuit=clients["ingestion"].get(
                "/circuits/{}/{}".format(weekend["season"], weekend["round"])
            )
        )
        images = ((found.get("circuit") or {}).get("imagery")) or []

    if images:
        return Backdrop(
            kind="venue",
            race_name=weekend.get("race_name", ""),
            circuit=weekend.get("circuit", ""),
            images=images,
        )

    fallback = await gather_optional(
        outlines=clients["ingestion"].get("/circuits/outlines", {"limit": 10})
    )
    return Backdrop(kind="circuits", outlines=fallback.get("outlines") or [])


class GlobeStop(BaseModel):
    """One race on the globe, and what clicking it should do."""

    season: int
    round: int
    race_name: str = ""
    circuit: str = ""
    country: str = ""
    #: None when the circuit has not been geocoded yet. The round is still
    #: listed, so counts of the season are right; it just has no marker.
    lat: Optional[float] = None
    lon: Optional[float] = None
    race_start_utc: Optional[str] = None
    #: "raced" — it has happened and been written up; "next" — the upcoming
    #: weekend; "scheduled" — later in the season. The frontend routes on this
    #: rather than recomputing it from dates, so the globe and the rest of the
    #: product cannot disagree about which race is next.
    status: str = "scheduled"


@router.get("/globe", response_model=List[GlobeStop])
async def globe(settings: Settings = Depends(get_settings)) -> List[GlobeStop]:
    """Every race of the season, with coordinates where we have them.

    A circuit with no coordinates comes back with ``lat``/``lon`` of None
    rather than (0, 0), which is in the Atlantic. Geocoding is a separate job
    on its own schedule and a new venue may not have run yet. The round stays
    in the list so "how many rounds have been run" counts the whole season,
    not just the part of it the map can draw.
    """
    clients = _clients(settings)
    season = datetime.now(timezone.utc).year

    fetched = await gather_optional(
        calendar=clients["ingestion"].get("/forward/calendar/{}".format(season)),
        upcoming=clients["ingestion"].get("/forward/next"),
    )
    calendar = fetched.get("calendar") or []
    next_round = (fetched.get("upcoming") or {}).get("round")
    now = datetime.now(timezone.utc)

    stops: List[GlobeStop] = []
    for weekend in calendar:
        found = await gather_optional(
            circuit=clients["ingestion"].get(
                "/circuits/{}/{}".format(season, weekend["round"])
            )
        )
        place = ((found.get("circuit") or {}).get("location")) or {}
        placed = place.get("lat") is not None and place.get("lon") is not None

        start = weekend.get("race_start_utc")
        has_run = False
        if start:
            try:
                has_run = datetime.fromisoformat(
                    start.replace("Z", "+00:00")
                ) <= now
            except ValueError:
                has_run = False

        if weekend["round"] == next_round:
            status = "next"
        elif has_run:
            status = "raced"
        else:
            status = "scheduled"

        stops.append(GlobeStop(
            season=season,
            round=weekend["round"],
            race_name=weekend.get("race_name", ""),
            circuit=weekend.get("circuit", ""),
            country=weekend.get("country", ""),
            lat=place["lat"] if placed else None,
            lon=place["lon"] if placed else None,
            race_start_utc=start,
            status=status,
        ))

    return stops


@router.get("/last-race", response_model=Optional[LastRaceView])
async def last_race(settings: Settings = Depends(get_settings)):
    """The most recent scored race. ``null`` when nothing has been scored yet.

    Driven from the scored record rather than from the calendar: a race that
    has run but not yet reconciled has nothing to say about accuracy, and a
    panel claiming otherwise would be the one place on the site where a result
    appears before it has been marked.
    """
    clients = _clients(settings)
    # /scores, not /track-record. The record is the aggregate across windows
    # and carries no individual races; the scores are the rows themselves.
    fetched = await gather_optional(
        scores=clients["scoring"].get("/scores", {"limit": 20})
    )
    scores = race_scores(fetched.get("scores") or [])
    if not scores:
        return None

    latest = max((s["season"], s["round"]) for s in scores)
    season, round_number = latest
    for_race = [s for s in scores if (s["season"], s["round"]) == latest]
    # The most-informed window that was actually scored, by the same
    # preference the rest of the product uses.
    best = next(
        (s for w in WINDOW_PREFERENCE for s in for_race if s["window"] == w),
        for_race[0],
    )

    detail = await gather_optional(
        results=clients["ingestion"].get(
            "/data/results", {"season": season, "round": round_number, "limit": 30}
        ),
        predictions=clients["prediction"].get(
            "/predictions/{}/{}".format(season, round_number)
        ),
    )
    results = sorted(
        [r for r in (detail.get("results") or []) if (r.get("position") or 0) > 0],
        key=lambda r: r["position"],
    )
    if not results:
        return None

    winner = results[0]
    forecast = next(
        (p for p in (detail.get("predictions") or [])
         if p.get("window") == best["window"]),
        None,
    )
    called, called_p, winner_p = None, None, None
    if forecast:
        rows = forecast.get("driver_probabilities") or []
        ranked = sorted(rows, key=lambda r: -(r.get("p_win") or 0))
        if ranked and ranked[0].get("p_win") is not None:
            called = ranked[0]["driver"]
            called_p = ranked[0]["p_win"]
        match = next((r for r in rows if r["driver"] == winner["driver"]), None)
        if match:
            winner_p = match.get("p_win")

    return LastRaceView(
        season=season,
        round=round_number,
        race_name=winner.get("race_name", ""),
        winner=winner.get("driver", ""),
        winner_team=winner.get("team", ""),
        podium=[
            {"position": r["position"], "driver": r.get("driver", ""),
             "team": r.get("team", "")}
            for r in results[:3]
        ],
        called_winner=called,
        called_winner_probability=called_p,
        winner_probability=winner_p,
        window=best["window"],
        markets=best.get("markets") or [],
    )


@router.get("/track-record", response_model=TrackRecordView)
async def track_record(
    season: Optional[int] = Query(None),
    settings: Settings = Depends(get_settings),
) -> TrackRecordView:
    """The public accuracy record.

    Deliberately unauthenticated. A track record behind a login is a marketing
    claim; the whole point is that anyone can check it.
    """
    clients = _clients(settings)
    params = {"season": season} if season is not None else None
    fetched = await gather_optional(
        record=clients["scoring"].get("/track-record", params),
        scores=clients["scoring"].get("/scores", dict(params or {}, limit=20)),
    )
    return TrackRecordView(
        record=fetched.get("record"),
        recent_scores=fetched.get("scores") or [],
        unavailable=Unavailable(panels=fetched["_unavailable"]),
    )


@router.get("/championship/{season}")
async def championship(
    season: int, settings: Settings = Depends(get_settings)
) -> Dict[str, Any]:
    """Title probabilities. Passes through, since there is nothing to aggregate."""
    clients = _clients(settings)
    return await clients["prediction"].get("/championship/{}".format(season))
