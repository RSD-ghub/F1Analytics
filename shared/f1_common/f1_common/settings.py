"""Base settings every service extends.

Each service subclasses ``ServiceSettings`` and pins its own ``service_name`` and
``mongo_database`` — a service may only ever talk to its own database, which is how
the per-service data ownership boundary is actually enforced.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class ServiceSettings(BaseSettings):
    """Configuration common to all four services."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Identity
    service_name: str = "f1-service"
    environment: str = "development"
    log_level: str = "INFO"
    #: "text" for a terminal, "json" for a log shipper (one object per line).
    log_format: str = "text"

    # Storage — mongo_database is overridden per service and must never be shared.
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_database: str = "f1_scratch"
    mongo_timeout_ms: int = 5000

    # Cache. Empty means off: every read goes to Mongo, which is how tests and
    # the bare-uvicorn dev setup run. See f1_common.cache.
    redis_url: str = ""

    # Push alerts (f1_common.notify). The same webhook the watchdog uses; the
    # race-weekend news ("forecast locked", "live feed on") can be turned off
    # on its own.
    alert_webhook_url: str = ""
    alert_webhook_format: str = "text"
    notify_race_events: bool = True
