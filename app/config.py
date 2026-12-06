"""All settings in one place, read from the environment / .env (see .env.example)."""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_JWT_SECRET = "dev-only-secret-change-me-before-deploying-0000"


class Settings(BaseSettings):
    # extra="ignore": the Node prototype's variables live in the same .env file.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "development"  # development | test | production

    # --- database (Supabase Postgres connection string) ---
    database_url: str = ""

    # --- auth ---
    jwt_secret: str = DEV_JWT_SECRET
    jwt_expire_minutes: int = 60 * 24 * 7

    # --- sign-up ---
    # Distributors can sign up only with this code (a distributor login sees every shop).
    # Blank = distributor sign-up is closed; retailers can always sign up.
    distributor_signup_code: str = ""

    # --- email (the sign-up codes) ---
    # Blank SMTP_HOST outside production: the email is written to the API's log instead.
    smtp_host: str = ""
    smtp_port: int = 587          # 587 = STARTTLS, 465 = TLS from the start
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""           # blank = SMTP_USER

    # --- web app origins allowed by CORS, comma-separated ---
    cors_origins: str = "http://localhost:5173"

    # --- Redis + Celery ---
    redis_url: str = "redis://localhost:6379/0"
    celery_eager: bool = False  # true = run tasks inline, no Redis or worker needed

    # --- LLM (intent extraction, explanations) ---
    anthropic_api_key: str = ""
    claude_model: str = "claude-opus-5-5"
    # Messaging agent (Unaiza): the models tried in order for intents and short replies,
    # then the numbered menu. "groq" today (decided 30 Nov 2026); "claude,groq" puts Claude first.
    llm_providers: str = "groq"
    claude_nlu_model: str = "claude-haiku-5-5"  # small and fast: the messaging agent's Claude model
    claude_timeout_seconds: float = 5.0
    groq_api_key: str = ""               # intent extraction (Unaiza); blank = numbered menu only
    groq_model: str = "openai/gpt-oss-20b"
    groq_reasoning_effort: str = "low"   # for reasoning models; blank = don't send it
    groq_timeout_seconds: float = 5.0    # then the numbered menu takes over
    # Engine explanations (Faizan): "llm" rewords chat quotes with the model chain above,
    # checked against the template; "template" = fixed wording only. No model key = template.
    explainer: str = "llm"

    # --- invoice photos (reconciliation) ---
    upload_dir: str = "uploads"
    max_upload_mb: int = 10

    # --- one-click demo login on the login page (development only; temporary) ---
    demo_login: bool = True

    # --- seed data ---
    demo_phone: str = "923001111111"
    seed_pin: str = ""  # PIN given to every seeded login; required by `python -m app.seed`

    @field_validator("jwt_secret")
    @classmethod
    def _blank_secret_means_dev_default(cls, value: str) -> str:
        # `JWT_SECRET=` left empty in .env must never mean "sign tokens with an empty key".
        return value.strip() or DEV_JWT_SECRET

    @property
    def llm_provider_list(self) -> list[str]:
        return [p.strip().lower() for p in self.llm_providers.split(",") if p.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def sqlalchemy_url(self) -> str:
        """Supabase gives `postgresql://...`; SQLAlchemy needs the driver named."""
        url = self.database_url
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if settings.env == "production" and settings.jwt_secret == DEV_JWT_SECRET:
        raise RuntimeError("Set JWT_SECRET before running in production.")
    return settings
