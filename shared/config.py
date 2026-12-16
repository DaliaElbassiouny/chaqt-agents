"""Central env-driven config. Loaded once, used by every agent."""
from __future__ import annotations

import os
from functools import lru_cache
from pydantic import BaseModel


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    v = os.environ.get(name, default)
    if required and not v:
        raise RuntimeError(f"Missing required env var: {name}")
    return v or ""


class Config(BaseModel):
    # Claude
    claude_api_key: str
    claude_model_strategic: str
    claude_model_execution: str
    claude_model_light: str

    # Scheduler
    scheduler_cron_enabled: bool

    # CHAQT
    chaqt_api_base: str
    chaqt_admin_email: str
    chaqt_admin_password: str

    # PostHog
    posthog_api_base: str
    posthog_project_id: str
    posthog_api_key: str

    # Resend
    resend_api_key: str
    resend_read_api_key: str
    resend_from: str

    # Apollo (for Expert Scout)
    apollo_api_key: str

    # Postgres
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str

    # Notifications
    whatsapp_dalia_number: str
    whatsapp_ahmed_number: str

    # Dashboard
    dashboard_basic_auth_user: str
    dashboard_basic_auth_pass: str

    # Runtime
    log_level: str


@lru_cache(maxsize=1)
def get_config() -> Config:
    return Config(
        claude_api_key=_env("CLAUDE_API_KEY", required=True),
        claude_model_strategic=_env("CLAUDE_MODEL_STRATEGIC", "claude-opus-4-7"),
        claude_model_execution=_env("CLAUDE_MODEL_EXECUTION", "claude-sonnet-4-6"),
        claude_model_light=_env("CLAUDE_MODEL_LIGHT", "claude-haiku-4-5"),

        scheduler_cron_enabled=_env("SCHEDULER_CRON_ENABLED", "false").lower() == "true",

        chaqt_api_base=_env("CHAQT_API_BASE", "https://api.chaqt.com"),
        chaqt_admin_email=_env("CHAQT_ADMIN_EMAIL", required=True),
        chaqt_admin_password=_env("CHAQT_ADMIN_PASSWORD", required=True),

        posthog_api_base=_env("POSTHOG_API_BASE", "https://eu.posthog.com"),
        posthog_project_id=_env("POSTHOG_PROJECT_ID", required=True),
        posthog_api_key=_env("POSTHOG_API_KEY", required=True),

        resend_api_key=_env("RESEND_API_KEY", ""),
        resend_read_api_key=_env("RESEND_READ_API_KEY", ""),
        resend_from=_env("RESEND_FROM", "hello@mail.chaqt.com"),

        apollo_api_key=_env("APOLLO_API_KEY", ""),

        postgres_host=_env("POSTGRES_HOST", "postgres"),
        postgres_port=int(_env("POSTGRES_PORT", "5432")),
        postgres_db=_env("POSTGRES_DB", "chaqt_agents"),
        postgres_user=_env("POSTGRES_USER", "chaqt_agents"),
        postgres_password=_env("POSTGRES_PASSWORD", required=True),

        whatsapp_dalia_number=_env("WHATSAPP_DALIA_NUMBER", ""),
        whatsapp_ahmed_number=_env("WHATSAPP_AHMED_NUMBER", ""),

        dashboard_basic_auth_user=_env("DASHBOARD_BASIC_AUTH_USER", "dalia"),
        dashboard_basic_auth_pass=_env("DASHBOARD_BASIC_AUTH_PASS", ""),

        log_level=_env("LOG_LEVEL", "INFO"),
    )
