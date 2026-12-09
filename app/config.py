"""Configuration: environment variables (.env) with runtime overrides stored in the DB.

Anything editable in the Settings page is looked up via `get_setting()`, which
prefers the DB value and falls back to the environment / default below.
"""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./data/shopper.db"
    host: str = "0.0.0.0"
    port: int = 8000

    # Optional HTTP basic auth for the web UI (recommended if exposed beyond localhost)
    app_user: str = "admin"
    app_password: str = ""

    # AI provider: "openrouter" (API key) or "claude_code" (local Claude Code CLI = your Claude subscription)
    ai_provider: str = "openrouter"
    claude_code_path: str = "claude"
    claude_code_model: str = "sonnet"        # alias (sonnet/opus/haiku) or full model id
    claude_code_cheap_model: str = "haiku"
    claude_code_background: bool = True      # also use it for listing filter + sale scoring
    claude_code_oauth_token: str = ""        # from `claude setup-token` (servers/Docker)

    # AI (OpenRouter, OpenAI-compatible)
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    ai_model: str = "anthropic/claude-opus-5.5"
    ai_cheap_model: str = "anthropic/claude-haiku-5.5"  # relevance filtering of listings
    ai_web_search: bool = True  # enable OpenRouter web plugin during research
    ai_web_max_results: int = 8

    # Search backend (all optional; results from every configured provider are merged)
    free_search: bool = True         # keyless web search via the ddgs library (Bing, DuckDuckGo, Google, ...)
    searxng_url: str = ""            # self-hosted SearXNG, e.g. http://searxng:8080 (JSON format enabled)
    brave_api_key: str = ""          # https://api-dashboard.search.brave.com (free tier)
    serpapi_key: str = ""            # https://serpapi.com – Google Shopping results with prices
    search_max_results: int = 20
    search_discovery_hours: int = 24 # how often tracking looks for new shops per product

    # Defaults
    default_region: str = "CH"  # CH | DE | AT
    default_currency: str = "CHF"
    check_interval_minutes: int = 120
    price_drop_alert_percent: float = 5.0

    # Sale watchers
    sale_check_interval_minutes: int = 240
    sale_relevance_threshold: int = 60   # 0-100, AI relevance needed for an alert
    sale_interests: str = ""             # free-text profile: activities, sizes, brands, no-gos

    # Notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    ntfy_url: str = ""  # e.g. https://ntfy.sh/my-secret-topic
    public_base_url: str = ""  # used for links in notifications, e.g. http://nas:8000

    # Fetching
    request_timeout: float = 25.0
    request_delay_seconds: float = 1.5  # politeness delay per host
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    use_curl_cffi: bool = True  # browser TLS impersonation if curl_cffi is installed


env = Env()

# Keys that may be overridden from the Settings page (stored in the DB).
EDITABLE_SETTINGS: dict[str, str] = {
    "ai_provider": "str",
    "free_search": "bool",
    "searxng_url": "str",
    "brave_api_key": "secret",
    "serpapi_key": "secret",
    "search_max_results": "int",
    "search_discovery_hours": "int",
    "claude_code_path": "str",
    "claude_code_model": "str",
    "claude_code_cheap_model": "str",
    "claude_code_background": "bool",
    "claude_code_oauth_token": "secret",
    "openrouter_api_key": "secret",
    "ai_model": "str",
    "ai_cheap_model": "str",
    "ai_web_search": "bool",
    "default_region": "str",
    "default_currency": "str",
    "check_interval_minutes": "int",
    "price_drop_alert_percent": "float",
    "sale_check_interval_minutes": "int",
    "sale_relevance_threshold": "int",
    "sale_interests": "str",
    "telegram_bot_token": "secret",
    "telegram_chat_id": "str",
    "ntfy_url": "secret",
    "public_base_url": "str",
}


def _coerce(kind: str, value: str):
    if kind == "bool":
        return str(value).lower() in ("1", "true", "yes", "on")
    if kind == "int":
        return int(float(value))
    if kind == "float":
        return float(value)
    return value


def get_setting(key: str):
    """DB override first, then environment/default."""
    from .db import read_setting  # local import to avoid cycles

    raw = read_setting(key)
    default = getattr(env, key)
    if raw is None or raw == "":
        return default
    try:
        return _coerce(EDITABLE_SETTINGS.get(key, "str"), raw)
    except (TypeError, ValueError):
        return default
