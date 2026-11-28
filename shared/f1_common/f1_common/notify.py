"""Race-weekend push alerts: "forecast locked", "live feed on".

The same webhook the scoring-service watchdog uses (``ALERT_WEBHOOK_URL``,
an ntfy topic for a phone push with no account, or Slack/Discord with
``ALERT_WEBHOOK_FORMAT=json``). These are news, not failures, so they can be
turned off on their own with ``NOTIFY_RACE_EVENTS=false``.

Fire and forget: a webhook that is down or slow never holds up a lock or the
live feed, and nothing here raises.
"""

import asyncio
import logging
import unicodedata
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5.0


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


async def send(url: str, title: str, message: str, body_format: str = "text",
               timeout: float = TIMEOUT_SECONDS) -> bool:
    """Post one alert. True when it was delivered; never raises."""
    url = (url or "").strip()
    if not url:
        return False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            if body_format == "json":
                text = "{}\n{}".format(title, message)
                response = await client.post(url, json={"text": text, "content": text})
            else:
                response = await client.post(url, content=message.encode("utf-8"),
                                             headers={"Title": _ascii(title), "Tags": "checkered_flag"})
            response.raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001 - an alert must never break its caller
        logger.warning("race alert not delivered: %s", exc)
        return False


def race_event(settings, title: str, message: str) -> Optional["asyncio.Task"]:
    """Send in the background when race alerts are on; returns the task."""
    if not getattr(settings, "notify_race_events", True):
        return None
    url = getattr(settings, "alert_webhook_url", "")
    if not url:
        return None
    logger.info("race alert: %s: %s", title, message)
    try:
        return asyncio.get_running_loop().create_task(
            send(url, title, message, getattr(settings, "alert_webhook_format", "text")))
    except RuntimeError:
        return None
