"""core-api configuration.

The only publicly reachable service. Everything the browser talks to comes
through here.
"""

from functools import lru_cache
from typing import List

from f1_common.settings import ServiceSettings


class Settings(ServiceSettings):
    service_name: str = "core-api"
    mongo_database: str = "f1_core"
    port: int = 8000

    # Downstream internal services.
    ingestion_service_url: str = "http://ingestion-service:8001"
    prediction_service_url: str = "http://prediction-service:8002"
    scoring_service_url: str = "http://scoring-service:8003"
    downstream_timeout_seconds: float = 10.0
    #: A race replay simulates every lap of a Grand Prix the first time it is
    #: asked for: tens of seconds, not the usual sub-second read.
    live_replay_timeout_seconds: float = 180.0
    #: Race replays and simulations per caller address per window. They need no
    #: sign-in and a new combination keeps prediction-service busy for tens of
    #: seconds, in the process that also locks forecasts. 0 turns it off.
    heavy_requests_per_window: int = 30
    heavy_window_seconds: float = 600.0

    # Auth. jwt_secret has no usable default on purpose — a weak signing key is
    # worse than a missing one, so it must be supplied via the environment.
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expiry_hours: int = 24

    # LLM (Inkling via Tinker). Held behind a swappable client interface so the
    # provider can change without touching domain code.
    llm_provider: str = "tinker"
    tinker_api_key: str = ""
    # Verified against Tinker's docs: the base already ends in /api/v1,
    # so the client appends /chat/completions and nothing more.
    tinker_base_url: str = (
        "https://tinker.thinkingmachines.dev/services/tinker-prod/oai/api/v1"
    )
    inkling_model: str = "thinkingmachines/Inkling"
    # Bernie rephrases supplied facts rather than solving problems, so
    # Tinker's 0.9 default buys latency and cost for nothing.
    inkling_reasoning_effort: str = "medium"

    # Browser origins allowed to call this API directly (nginx-fronted deploys
    # are same-origin and do not need an entry here).
    cors_allow_origins: List[str] = ["http://localhost:3000", "http://localhost:5173"]


    # LLM budgets. Only meaningful once the app has a public URL, where the
    # number of callers stops being one. Per-user first so one abusive account
    # cannot deny everyone else; the global ceiling behind it because per-user
    # limits multiply by however many accounts someone can register.
    bernie_calls_per_user_per_day: int = 20
    bernie_calls_per_day: int = 500
    # What Bernie looks up beyond the weekend's facts pack (lap times, past
    # results at the circuit, head-to-heads): "rules" picks look-ups from the
    # question with no model call, "model" lets the model choose (one extra
    # call per turn), "off" looks nothing up. See services/bernie_lookups.py.
    bernie_lookups: str = "rules"

    # Behind a proxy (Caddy in production, Tailscale Funnel on the Mac), every
    # request arrives from the proxy's address; set this so rate limits key on
    # the real client. Leave it off when core-api is reachable directly, or
    # callers can pick their own key.
    trust_forwarded_for: bool = False

    # Accounts allowed to run the site's own controls (today: connecting the
    # F1TV account that FastF1 signs in with). Comma-separated emails, case
    # ignored. Empty means nobody, so a fresh deployment exposes nothing.
    admin_emails: str = ""

    def is_admin(self, email: str) -> bool:
        return _listed(email, self.admin_emails)

    # Who may create an account. Comma-separated emails, case ignored; admins
    # are always allowed. Empty means anyone, which is right on a laptop and
    # wrong once the site has a public link (a stranger's account spends the
    # Bernie budget like anyone's).
    signup_emails: str = ""

    def may_register(self, email: str) -> bool:
        if not self.signup_emails.strip():
            return True
        return _listed(email, self.signup_emails) or self.is_admin(email)

    # Password reset email. Without SMTP_HOST the link is logged instead,
    # which is fine on a laptop and wrong on a public deployment.
    public_base_url: str = "http://localhost:5173"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_sender: str = ""
    smtp_starttls: bool = True

    # Race-day weather, shown on Next Race and given to Bernie. Open-Meteo needs
    # no key. Empty URL turns the panel off (for a host with no egress).
    weather_forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_timeout_seconds: float = 5.0


def _listed(email: str, csv: str) -> bool:
    wanted = {e.strip().lower() for e in csv.split(",") if e.strip()}
    return bool(email) and email.strip().lower() in wanted


@lru_cache
def get_settings() -> Settings:
    return Settings()
