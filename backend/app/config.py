# Centralized app configuration. All values are read from environment
# variables (or a local .env file when developing) so the same code runs
# unchanged on a laptop, Render, or anywhere else — only the env vars differ.
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_file=".env" lets `uvicorn` pick up backend/.env locally; in
    # production (Render) the real environment variables are used instead
    # and no .env file needs to exist.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mongodb_uri: str
    mongodb_db_name: str = "equi_metrics"
    jwt_secret: str
    jwt_expire_minutes: int = 60 * 24 * 7  # 7 days
    resend_api_key: str = ""
    resend_from_email: str = "Equi-Metrics <onboarding@resend.dev>"
    frontend_url: str = "http://localhost:5173"
    # Optional regex matched against the request Origin header, in addition
    # to frontend_url — lets CORS also allow e.g. Vercel's per-branch/PR
    # preview URLs (which don't match any single fixed frontend_url) without
    # opening things up to arbitrary origins. Empty by default: unset means
    # only frontend_url + localhost work, exactly like before. See README
    # for how to set this once you know your Vercel project's URL pattern.
    frontend_preview_origin_regex: str = ""

    # Stripe billing. All blank by default — like resend_api_key, billing
    # endpoints just 503 rather than the app refusing to start, since most
    # local dev/testing doesn't need a real Stripe account configured.
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_default_price_id: str = ""
    # Other price ids a client may ask for (comma-separated). Empty = only
    # the default price can be bought; a client-chosen price is never
    # passed to Stripe unless it's listed here.
    stripe_allowed_price_ids: str = ""
    stripe_checkout_success_url: str = ""
    stripe_checkout_cancel_url: str = ""

    # LLM layer (see ROADMAP.md). Off by default: with llm_enabled false no
    # route exposes it. "ollama" is the local dev/eval backend; "bedrock" is
    # the hosted production backend and needs bedrock_model_id plus AWS
    # credentials in the environment.
    llm_enabled: bool = False
    llm_backend: str = "ollama"
    ollama_model: str = "qwen3.5:9b"
    ollama_base_url: str = "http://localhost:11434"
    bedrock_model_id: str = ""
    bedrock_region: str = "us-east-1"
    # A cold local model can take over a minute to load and answer.
    llm_timeout_seconds: float = 120.0
    # Ollama's default 4096-token context silently truncates the agent's
    # prompt (system prompt + tool results), so it's set explicitly.
    ollama_num_ctx: int = 16384
    ollama_num_predict: int = 1536
    # Per-million-token prices used only to log an estimated cost per race
    # preview. $0 by default (local Ollama); set them if a paid backend is
    # ever switched on.
    llm_price_input_per_mtok: float = 0.0
    llm_price_output_per_mtok: float = 0.0
    # Race previews run a sync agent in FastAPI's shared worker threads, so
    # they're bounded in time and in how many run at once (a slow local model
    # must not tie up the threads every other request needs).
    llm_preview_time_budget_seconds: float = 180.0
    llm_max_concurrent_previews: int = 2

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_must_be_long_enough(cls, value: str) -> str:
        # A short/guessable secret lets an attacker forge access tokens for
        # any user — fail loudly at startup (like a missing required env
        # var already does) rather than quietly accepting e.g. the
        # .env.example placeholder "changeme". 32 bytes matches PyJWT's own
        # recommended minimum for HS256 (see the InsecureKeyLengthWarning
        # it raises below that).
        if len(value) < 32:
            raise ValueError(f"JWT_SECRET must be at least 32 characters long (got {len(value)})")
        return value

    @field_validator("stripe_secret_key")
    @classmethod
    def _stripe_secret_key_must_look_right(cls, value: str) -> str:
        if value and not value.startswith("sk_"):
            raise ValueError("STRIPE_SECRET_KEY must start with 'sk_' (test or live)")
        return value

    @field_validator("stripe_webhook_secret")
    @classmethod
    def _stripe_webhook_secret_must_look_right(cls, value: str) -> str:
        if value and not value.startswith("whsec_"):
            raise ValueError("STRIPE_WEBHOOK_SECRET must start with 'whsec_'")
        return value


# Instantiated once at import time. Pydantic validates all required fields
# (mongodb_uri, jwt_secret) immediately, so a missing env var fails loudly
# at startup instead of surfacing as a confusing error mid-request.
settings = Settings()
