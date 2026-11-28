"""Race replays and simulations are budgeted per address; /docs is hidden in production."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.routers import dashboard
from app.services import rate_limit as rl


class _Client:
    def __init__(self, *args, **kwargs):
        pass

    async def get(self, path, params=None):
        return {"path": path}


def _app(monkeypatch, **overrides):
    rl.limiter = rl.RateLimiter()
    monkeypatch.setattr(dashboard, "ServiceClient", _Client)
    monkeypatch.setattr(dashboard, "_clients", lambda s: {"prediction": _Client()})
    settings = Settings(jwt_secret="x" * 32, **overrides)
    app = FastAPI()
    app.include_router(dashboard.router)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def test_replays_and_simulations_share_one_budget_per_address(monkeypatch):
    client = _app(monkeypatch, heavy_requests_per_window=3)
    assert client.get("/live-replay/2025/7").status_code == 200
    assert client.get("/race-simulation/2025/7").status_code == 200
    assert client.get("/live-replay/2025/8").status_code == 200
    blocked = client.get("/race-simulation/2025/8")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0


def test_zero_turns_the_budget_off(monkeypatch):
    client = _app(monkeypatch, heavy_requests_per_window=0)
    for _ in range(50):
        assert client.get("/live-replay/2025/7").status_code == 200


def test_the_window_forgets_an_address_once_it_is_empty():
    now = [0.0]
    limiter = rl.RateLimiter(clock=lambda: now[0])
    limit = rl.Limit(2, 60)
    limiter.hit("heavy:a")
    now[0] = 61.0
    assert limiter.retry_after("heavy:a", limit) is None
    assert "heavy:a" not in limiter._hits


def test_docs_hidden_only_in_production():
    from app.main import docs_urls

    assert docs_urls("production") == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    assert docs_urls("development") == {}
