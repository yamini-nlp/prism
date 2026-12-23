import os
import secrets
from typing import List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.llm_config import DEFAULT_JUDGE_MODEL

_DEFAULT_ALLOWED_ORIGINS = "http://localhost:3000,http://127.0.0.1:3000,https://prism-nine-tau.vercel.app"
_DEV_ENVIRONMENTS = {"development", "dev", "test", "testing", "local"}
EVAL_SCHEDULER_TOKEN_MIN_LENGTH = 16
METRICS_TOKEN_MIN_LENGTH = 16
_PUBLIC_JWT_SECRETS = {
    "dev-insecure-secret-change-me",
    "change_this_to_a_long_random_secret",
    "any_random_string_for_local_dev",
    "paste_a_long_random_string_here",
}
_SECRET_ENV_VARS_REQUIRED_IN_PRODUCTION = [
    "GROQ_API_KEY",
    "JWT_SECRET_KEY",
    "DATABASE_URL",
    "REDIS_URL",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = Field(default="development", alias="ENVIRONMENT")
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    allowed_origins: str = Field(default=_DEFAULT_ALLOWED_ORIGINS, alias="ALLOWED_ORIGINS")
    database_url: str = Field(
        default="postgresql+asyncpg://prism:prism@localhost:5432/prism",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    jwt_secret_key: str = Field(default="", alias="JWT_SECRET_KEY", validate_default=True)
    metrics_token: Optional[str] = Field(default=None, alias="METRICS_TOKEN")
    jwt_access_token_expire_minutes: int = Field(default=30, alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES")
    jwt_refresh_token_expire_days: int = Field(default=30, alias="JWT_REFRESH_TOKEN_EXPIRE_DAYS")
    max_upload_size_bytes: int = Field(default=20 * 1024 * 1024, alias="MAX_UPLOAD_SIZE_BYTES")
    max_request_body_bytes: int = Field(default=25 * 1024 * 1024, alias="MAX_REQUEST_BODY_BYTES")
    request_timeout_seconds: float = Field(default=60.0, alias="REQUEST_TIMEOUT_SECONDS")
    otel_service_name: str = Field(default="prism-backend", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str = Field(default="http://localhost:4317", alias="OTEL_EXPORTER_OTLP_ENDPOINT")
    otel_exporter_otlp_insecure: bool = Field(default=True, alias="OTEL_EXPORTER_OTLP_INSECURE")
    otel_traces_enabled: bool = Field(default=False, alias="OTEL_TRACES_ENABLED")
    reranker_enabled: bool = Field(default=True, alias="RERANKER_ENABLED")
    eval_judge_model: str = Field(default=DEFAULT_JUDGE_MODEL, alias="EVAL_JUDGE_MODEL")
    eval_admin_emails: str = Field(default="", alias="EVAL_ADMIN_EMAILS")
    eval_user_max_runs_per_hour: int = Field(default=2, ge=1, alias="EVAL_USER_MAX_RUNS_PER_HOUR")
    eval_daily_cap: int = Field(default=5, ge=1, alias="EVAL_DAILY_CAP")
    eval_schedule_enabled: bool = Field(default=False, alias="EVAL_SCHEDULE_ENABLED")
    eval_schedule_interval_minutes: int = Field(default=1440, ge=5, le=525600, alias="EVAL_SCHEDULE_INTERVAL_MINUTES")
    eval_scheduler_token: Optional[str] = Field(default=None, alias="EVAL_SCHEDULER_TOKEN")
    migration_timeout_seconds: float = Field(default=60.0, gt=0, alias="MIGRATION_TIMEOUT_SECONDS")

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return value
        if value.startswith("postgres://"):
            return "postgresql+asyncpg://" + value[len("postgres://"):]
        if value.startswith("postgresql://"):
            return "postgresql+asyncpg://" + value[len("postgresql://"):]
        return value

    @field_validator("redis_url", mode="before")
    @classmethod
    def _normalize_redis_url(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return value
        value = value.strip()
        if not value.startswith(("redis://", "rediss://", "unix://")):
            return "redis://" + value
        return value

    @field_validator("jwt_secret_key", mode="after")
    @classmethod
    def _replace_unsafe_jwt_secret(cls, value: str) -> str:
        if not value.strip() or value.strip() in _PUBLIC_JWT_SECRETS:
            return secrets.token_urlsafe(48)
        return value

    @property
    def is_development(self) -> bool:
        return self.environment.lower() in _DEV_ENVIRONMENTS

    @property
    def eval_scheduler_token_clean(self) -> str:
        return (self.eval_scheduler_token or "").strip()

    @property
    def metrics_token_clean(self) -> str:
        return (self.metrics_token or "").strip()

    @property
    def eval_admin_email_set(self) -> frozenset[str]:
        return frozenset(email.strip().lower() for email in self.eval_admin_emails.split(",") if email.strip())

    @property
    def allowed_origins_list(self) -> List[str]:
        origins = []
        for origin in self.allowed_origins.split(","):
            origin = origin.strip()
            if not origin:
                continue
            origin = origin.rstrip("/")
            origins.append(origin)
        for default_origin in (
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "https://prism-nine-tau.vercel.app",
        ):
            if default_origin not in origins:
                origins.append(default_origin)
        return origins

    @property
    def allowed_origin_regex(self) -> str:
        return r"^https:\/\/prism(-[a-z0-9]+)*\.vercel\.app$"


def _fail_fast_on_missing_secrets(current_settings: "Settings") -> None:
    if current_settings.is_development:
        return
    missing = [name for name in _SECRET_ENV_VARS_REQUIRED_IN_PRODUCTION if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "Missing required environment variables for environment "
            f"'{current_settings.environment}': {', '.join(missing)}"
        )


settings = Settings()
_fail_fast_on_missing_secrets(settings)

