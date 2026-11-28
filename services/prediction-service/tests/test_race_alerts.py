"""The "forecast locked" push and the shared notifier behind it."""

import asyncio

import httpx

from f1_common import notify

from app.models.schemas import LockWindow
from app.services.scheduler import locked_alert


class Prob:
    def __init__(self, driver, p_win, p_podium):
        self.driver, self.p_win, self.p_podium = driver, p_win, p_podium


class Quality:
    def __init__(self, complete=True, notes=""):
        self.complete, self.notes = complete, notes


class Prediction:
    def __init__(self, probs, quality=None):
        self.driver_probabilities = probs
        self.data_quality = quality or Quality()


class Weekend:
    race_name = "Abu Dhabi Grand Prix"
    round = 22


def test_the_locked_message_names_the_favourites():
    title, message = locked_alert(Weekend(), LockWindow.FINAL_GRID, Prediction(
        [Prob("A", 0.41, 0.8), Prob("B", 0.3, 0.7), Prob("C", 0.1, 0.4), Prob("D", 0.05, 0.2)]))
    assert title == "Final grid forecast locked: Abu Dhabi Grand Prix"
    assert message == "Win: A 41%, B 30%, C 10%"
    title, message = locked_alert(Weekend(), LockWindow.PRE_QUALI, Prediction(
        [Prob("A", None, 0.6), Prob("B", None, 0.7)], Quality(False, "1 prior round missing")))
    assert message.startswith("Podium: B 70%, A 60%")
    assert "incomplete data: 1 prior round missing" in message


def test_send_posts_ntfy_and_json_shapes_and_never_raises(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert asyncio.run(notify.send("https://ntfy.sh/t", "São Paulo", "hi"))
    assert seen[0].headers["Title"] == "Sao Paulo" and seen[0].content == b"hi"
    assert asyncio.run(notify.send("https://hooks/x", "T", "m", body_format="json"))
    assert b'"content"' in seen[1].content
    assert not asyncio.run(notify.send("", "T", "m"))

    def broken(request):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(broken), **kw))
    assert not asyncio.run(notify.send("https://ntfy.sh/t", "T", "m"))


def test_race_event_respects_the_switch():
    class S:
        alert_webhook_url = "https://ntfy.sh/t"
        notify_race_events = False
    assert notify.race_event(S(), "t", "m") is None
    S.notify_race_events = True
    S.alert_webhook_url = ""
    assert notify.race_event(S(), "t", "m") is None
