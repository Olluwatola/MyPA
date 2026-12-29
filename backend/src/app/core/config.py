import os
import re
from enum import Enum

from dotenv import load_dotenv
from pydantic import SecretStr, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .integrations.google_scopes import REQUIRED_SCOPES


class AppSettings(BaseSettings):
    APP_NAME: str = "MyPA"
    APP_DESCRIPTION: str | None = "MyPA — multitenant AI-native personal assistant"
    APP_VERSION: str | None = "0.1.0"
    LICENSE_NAME: str | None = None
    CONTACT_NAME: str | None = None
    CONTACT_EMAIL: str | None = None


class CryptSettings(BaseSettings):
    SECRET_KEY: SecretStr = SecretStr("secret-key")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7


class FileLoggerSettings(BaseSettings):
    FILE_LOG_MAX_BYTES: int = 10 * 1024 * 1024
    FILE_LOG_BACKUP_COUNT: int = 5
    FILE_LOG_FORMAT_JSON: bool = True
    FILE_LOG_LEVEL: str = "INFO"
    # Log file name. None → auto: "worker.log" in the ARQ worker process, "app.log" in the API.
    # Keeping the two processes on separate files avoids them fighting over the same handle on
    # rotation (Windows raises WinError 32) and lets each be searched on its own.
    FILE_LOG_NAME: str | None = None

    # Include request ID, path, method, client host, and status code in the file log
    FILE_LOG_INCLUDE_REQUEST_ID: bool = True
    FILE_LOG_INCLUDE_PATH: bool = True
    FILE_LOG_INCLUDE_METHOD: bool = True
    FILE_LOG_INCLUDE_CLIENT_HOST: bool = True
    FILE_LOG_INCLUDE_STATUS_CODE: bool = True


class ConsoleLoggerSettings(BaseSettings):
    CONSOLE_LOG_LEVEL: str = "INFO"
    CONSOLE_LOG_FORMAT_JSON: bool = False

    # Include request ID, path, method, client host, and status code in the console log
    CONSOLE_LOG_INCLUDE_REQUEST_ID: bool = False
    CONSOLE_LOG_INCLUDE_PATH: bool = False
    CONSOLE_LOG_INCLUDE_METHOD: bool = False
    CONSOLE_LOG_INCLUDE_CLIENT_HOST: bool = False
    CONSOLE_LOG_INCLUDE_STATUS_CODE: bool = False


class DatabaseSettings(BaseSettings):
    pass


class PostgresSettings(DatabaseSettings):
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_SERVER: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "postgres"
    POSTGRES_SYNC_PREFIX: str = "postgresql://"
    POSTGRES_ASYNC_PREFIX: str = "postgresql+asyncpg://"
    POSTGRES_URL: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def POSTGRES_URI(self) -> str:
        credentials = f"{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
        location = f"{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        return f"{credentials}@{location}"


class FirstUserSettings(BaseSettings):
    ADMIN_NAME: str = "admin"
    ADMIN_EMAIL: str = "admin@admin.com"
    ADMIN_PASSWORD: str = "!Ch4ng3Th1sP4ssW0rd!"


class TestSettings(BaseSettings): ...


class RedisCacheSettings(BaseSettings):
    REDIS_CACHE_HOST: str = "localhost"
    REDIS_CACHE_PORT: int = 6379

    @computed_field  # type: ignore[prop-decorator]
    @property
    def REDIS_CACHE_URL(self) -> str:
        return f"redis://{self.REDIS_CACHE_HOST}:{self.REDIS_CACHE_PORT}"


class ClientSideCacheSettings(BaseSettings):
    CLIENT_CACHE_MAX_AGE: int = 60


class RedisQueueSettings(BaseSettings):
    REDIS_QUEUE_HOST: str = "localhost"
    REDIS_QUEUE_PORT: int = 6379


class EnvironmentOption(str, Enum):
    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


class EnvironmentSettings(BaseSettings):
    ENVIRONMENT: EnvironmentOption = EnvironmentOption.LOCAL


class CORSSettings(BaseSettings):
    # The browser only talks to the web server, which forwards /api/*, so nothing needs an origin here.
    CORS_ORIGINS: list[str] = []
    CORS_METHODS: list[str] = ["*"]
    CORS_HEADERS: list[str] = ["*"]


class FrontendSettings(BaseSettings):
    # Base URL of the web app. The integration callbacks (Google email/calendar, Notion)
    # redirect to fixed paths under it, chosen by the `return_to` cookie set on /connect.
    FRONTEND_URL: str = "http://localhost:3000"


class SmtpSettings(BaseSettings):
    # Outgoing mail for password reset. Required in production; locally, with no host, the link is logged.
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587  # STARTTLS; 465 for TLS from the start
    SMTP_USER: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    SMTP_FROM: str = ""


class GoogleOAuthSettings(BaseSettings):
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: SecretStr = SecretStr("")
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/api/v1/auth/google/callback"
    # Where the Google callback redirects the browser after issuing tokens.
    FRONTEND_OAUTH_CALLBACK_URL: str = "http://localhost:3000/auth/callback"


class TokenEncryptionSettings(BaseSettings):
    # Reversible-encryption key for third-party OAuth tokens (see core/crypto.py) — a
    # distinct security boundary from SECRET_KEY, with its own rotation story. Must be a
    # valid Fernet key (32 url-safe base64-encoded bytes); generate with:
    # `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
    TOKEN_ENCRYPTION_KEY: SecretStr = SecretStr("oROiaiuWqk0rWj8kwTCFgI5crDnAP5QHYZHxg8JXLN0=")


class GoogleIntegrationSettings(BaseSettings):
    """Google OAuth settings for the email/calendar integrations flow — distinct from
    `GoogleOAuthSettings` (login). Google validates the exact registered redirect URI per
    client, so login and integrations need their own, separately-registered URIs even
    though both use the same `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`."""

    GOOGLE_INTEGRATIONS_REDIRECT_URI: str = "http://localhost:8000/api/v1/integrations/google/callback"
    # Both scopes requested together in one consent grant (see integrations_google.py).
    GOOGLE_GMAIL_CALENDAR_SCOPES: str = (
        "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/calendar.readonly"
    )
    @field_validator("GOOGLE_GMAIL_CALENDAR_SCOPES")
    @classmethod
    def with_required_scopes(cls, value: str) -> str:
        """An .env written before a permission was needed still asks for it."""
        return " ".join(dict.fromkeys([*value.split(), *REQUIRED_SCOPES]))

    # Public HTTPS URL Calendar's events.watch() pushes change notifications to.
    GOOGLE_CALENDAR_WEBHOOK_URL: str = "http://localhost:8000/api/v1/webhooks/google/calendar"
    # How much of one event is read (title and location share the field limit).
    CALENDAR_DESCRIPTION_MAX_CHARS: int = 2000
    CALENDAR_MAX_ATTENDEES: int = 20
    CALENDAR_FIELD_MAX_CHARS: int = 300


class GooglePubSubSettings(BaseSettings):
    """Deliberately no field for GCP service-account credentials —
    `google-cloud-pubsub` reads `GOOGLE_APPLICATION_CREDENTIALS` (a file path) directly
    from the OS environment via standard Application Default Credentials; reinventing
    that as a pydantic field would fight the library's own auth resolution.

    Full resource paths (`projects/<project>/topics/<topic>`,
    `projects/<project>/subscriptions/<sub>`), not bare names — simpler than deriving the
    project id separately when the pull worker needs the full path either way."""

    GOOGLE_PUBSUB_TOPIC: str = ""
    GOOGLE_PUBSUB_SUBSCRIPTION: str = ""

    # Without this a failed check would print the whole input, secrets included.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    @model_validator(mode="after")
    def check_pubsub_paths(self) -> "GooglePubSubSettings":
        """Each value is empty or a full resource path, and both are set or neither. The error names
        the variable and the expected shape, never the value."""
        for name, kind in (("GOOGLE_PUBSUB_TOPIC", "topics"), ("GOOGLE_PUBSUB_SUBSCRIPTION", "subscriptions")):
            value = getattr(self, name)
            if value and not re.fullmatch(rf"projects/[^/]+/{kind}/[^/]+", value):
                raise ValueError(f"{name} must be empty or a full path: projects/<project-id>/{kind}/<name>")
        if bool(self.GOOGLE_PUBSUB_TOPIC) != bool(self.GOOGLE_PUBSUB_SUBSCRIPTION):
            raise ValueError("Set both GOOGLE_PUBSUB_TOPIC and GOOGLE_PUBSUB_SUBSCRIPTION, or neither.")
        return self


class LlmTierSettings(BaseSettings):
    """Tier = a quality/cost band (high/medium/low), not a specific provider. Each tier
    picks a provider profile; model names for ALL providers are pre-filled per tier
    regardless of which one is actually selected, so flipping *_PROVIDER alone swaps the
    backing model — no other change needed. All tiers currently default to Gemini (requested
    2026-12-04); flip any *_PROVIDER back to anthropic/openai/ollama/openrouter per tier to re-mix.

    Gemini and OpenRouter ride the same OpenAI-compatible adapter as `openai`/`ollama` (both expose
    an OpenAI-compatible endpoint); each is a provider profile, not a new adapter."""

    LLM_TIER_HIGH_PROVIDER: str = "gemini"
    LLM_TIER_HIGH_ANTHROPIC_MODEL: str = "claude-opus-5"
    LLM_TIER_HIGH_OPENAI_MODEL: str = "gpt-5"
    # No stable 3.x "pro" text model yet, and the newest flash (3.8) is demand-throttled — high rides
    # the stable gemini-3.5-flash for now (same as medium); bump when a reliable higher tier lands.
    LLM_TIER_HIGH_GEMINI_MODEL: str = "gemini-3.5-flash"
    LLM_TIER_HIGH_OLLAMA_MODEL: str = "llama3.1:70b"
    LLM_TIER_HIGH_OPENROUTER_MODEL: str = "anthropic/claude-opus-5"

    LLM_TIER_MEDIUM_PROVIDER: str = "gemini"
    LLM_TIER_MEDIUM_ANTHROPIC_MODEL: str = "claude-sonnet-5"
    LLM_TIER_MEDIUM_OPENAI_MODEL: str = "gpt-5-mini"
    LLM_TIER_MEDIUM_GEMINI_MODEL: str = "gemini-3.5-flash"
    LLM_TIER_MEDIUM_OLLAMA_MODEL: str = "llama3.1:8b"
    LLM_TIER_MEDIUM_OPENROUTER_MODEL: str = "openai/gpt-5-mini"

    LLM_TIER_LOW_PROVIDER: str = "gemini"
    LLM_TIER_LOW_ANTHROPIC_MODEL: str = "claude-haiku-4-5"
    LLM_TIER_LOW_OPENAI_MODEL: str = "gpt-5-nano"
    LLM_TIER_LOW_GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    LLM_TIER_LOW_OLLAMA_MODEL: str = "llama3.1:8b"
    LLM_TIER_LOW_OPENROUTER_MODEL: str = "openai/gpt-5-nano"

    ANTHROPIC_API_KEY: SecretStr = SecretStr("")
    OPENAI_API_KEY: SecretStr = SecretStr("")
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    GEMINI_API_KEY: SecretStr = SecretStr("")
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    # OpenRouter: one key, many vendors' models (ids are "vendor/model"). Same OpenAI-compatible adapter.
    OPENROUTER_API_KEY: SecretStr = SecretStr("")
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OLLAMA_BASE_URL: str = "http://localhost:11434/v1"
    # Ollama ignores this value's contents, but the OpenAI-compatible adapter always
    # sends an Authorization header — a placeholder avoids a special-cased "no auth"
    # branch just for one provider profile.
    OLLAMA_API_KEY: SecretStr = SecretStr("ollama")

    # Per-user daily token cap, enforced in LlmService.complete before the provider call
    # (Feature 1.10.10.a). 0 = disabled (default) so local/Ollama dev is never gated — the ledger
    # still counts Ollama tokens though cost is $0. Set a real value in production. UTC-day grain
    # (reuses usage_today's coarse SUM); a per-zone reset can follow if wanted.
    LLM_DAILY_TOKEN_CAP: int = 0
    # One attempt at a model call, in seconds: while the user waits for a reply, and otherwise.
    LLM_CHAT_TIMEOUT_SECONDS: float = 60
    LLM_TIMEOUT_SECONDS: float = 240
    CHAT_REPLY_DEADLINE_SECONDS: float = 570  # just under the reply jobs' 600s limit (core/worker.py)


class MemorySettings(BaseSettings):
    EMBEDDING_MODEL_NAME: str = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_DIMENSION: int = 384  # column type is dimension-fixed at the DB level — a model
    #                                 swap to a different dimension needs a new migration too.
    CONFIDENCE_THRESHOLD: float = 0.7  # decided 2026-08-28, added to code for the first time here.
    MEMORY_RETRIEVAL_TOP_K: int = 5  # no PRD spec — reasonable default, tune later.
    # Memories further than this (cosine distance) from the query are not retrieved. Picked from
    # `src/scripts/eval_samples.py` (all-MiniLM-L6-v2): wanted matches 0.39-0.77, unrelated 0.81+.
    MEMORY_MAX_COSINE_DISTANCE: float = 0.8
    # Upper bound on the characters of one extraction input; longer content is trimmed from the
    # start, keeping the most recent tail (engine-1 fix 1). ~3k tokens — headroom for a batched
    # conversation or a long email without blowing the model's useful window. Still one call.
    EXTRACTION_MAX_INPUT_CHARS: int = 12000


class TaskSettings(BaseSettings):
    # Near-duplicate skip for extracted tasks (email/conversation/calendar only — Notion
    # dedups via its kept notion_block_link rows). Decided 2026-09-24.
    # Since 1.20 this only shortlists: pairs at or above it are put to the duplicate judge.
    TASK_DEDUP_SIMILARITY_THRESHOLD: float = 0.45
    # 1.18: how close a title must be to one the assistant already handled in that message.
    HANDLED_TITLE_SIMILARITY: float = 0.75
    NOTION_DAILY_QUESTION_LIMIT: int = 7
    CONFIRMATION_TTL_HOURS: int = 24  # an unanswered write confirmation expires (1.19)
    TASK_DEDUP_LOOKBACK_DAYS: int = 60
    # Upper bound on how many existing tasks one dedup pass compares against (newest first).
    TASK_DEDUP_MAX_EXISTING_TASKS: int = 500


class GoalSettings(BaseSettings):
    # Near-duplicate skip for goals auto-created from chat/email and for onboarding
    # suggestions (Notion dedups via notion_block_link). Same values as tasks today, kept
    # separate so each can be tuned on real data. Decided 2026-09-24.
    GOAL_DEDUP_SIMILARITY_THRESHOLD: float = 0.45
    GOAL_DEDUP_LOOKBACK_DAYS: int = 60
    GOAL_DEDUP_MAX_EXISTING_GOALS: int = 200
    # Cosine threshold for grouping a run's onboarding summaries into topic clusters before
    # synthesis (1.10.9 / N-19). Defaults to the goal-dedup threshold; kept separate so the
    # clustering can be tuned without moving the dedup bar.
    ONBOARDING_CLUSTER_SIMILARITY_THRESHOLD: float = 0.85
    # Cap on the open goals shown to any LLM prompt (extraction, Notion, chat) and compared
    # by Notion goal resolution — newest first.
    GOAL_CONTEXT_MAX_OPEN_GOALS: int = 30
    # Minimum LLM-reported confidence to accept an AI task -> goal link.
    TASK_GOAL_LINK_CONFIDENCE_THRESHOLD: float = 0.7


class GoalHorizonSettings(BaseSettings):
    # Feature 1.10.13 — the manual-create horizon guess (engine #10). A set target_date is
    # decisive: within this many months → short_term in code with no LLM call; further out →
    # long_term. Only a missing target_date reaches the `medium` model.
    GOAL_HORIZON_SHORT_TERM_MONTHS: int = 4
    # Cap on learned preferences fed into the horizon matrix (bounded like the briefing; other
    # open goals reuse GOAL_CONTEXT_MAX_OPEN_GOALS via load_open_goals).
    GOAL_HORIZON_PREFERENCES_LIMIT: int = 8


class ChatAgentSettings(BaseSettings):
    # Token budget for the verbatim recent chat history (the "tail") before older turns fold into
    # the conversation's running summary. Driven by a char/4 estimate (core/llm/context.py), so
    # it's approximate; one budget for all tiers for now (tier-aware sizing deferred).
    CHAT_HISTORY_TOKEN_BUDGET: int = 1500
    # A single message/memory larger than this has its middle summarized (head + tail kept verbatim).
    CHAT_MAX_ITEM_TOKENS: int = 800
    # Cap on learned preferences preloaded into the agent prompt.
    CHAT_MAX_PREFERENCES: int = 10
    # Upper bound on turns scanned per assembly (newest first).
    CHAT_HISTORY_SCAN_LIMIT: int = 200
    # Step budget (model tool-rounds) for a planned multi-step agent run — higher than the
    # default single-request budget because a plan works through several tool calls (slice 7).
    CHAT_PLAN_MAX_STEPS: int = 10

    # Debounced memory extraction (Feature 1.10.8). Instead of one high-tier extraction call per
    # chat turn, a single batch call runs once a conversation goes quiet (idle) or hits a cap:
    #   - IDLE_SECONDS: quiet gap after the last turn before the pending user turns are extracted.
    #   - MAX_MESSAGES: unextracted user turns that force an extraction mid-chat (a non-stop chat
    #     still gets extracted); also the per-call batch size cap.
    #   - MAX_SESSION_SECONDS: age of the oldest unextracted user turn that forces an extraction
    #     (a slow but never-idle trickle still gets extracted).
    # The crash-backstop sweep cron runs every 15 min (hardcoded in core/worker.py, like the
    # briefing scan) — it only needs to be coarser than the idle window.
    CHAT_EXTRACTION_IDLE_SECONDS: int = 300
    CHAT_EXTRACTION_MAX_MESSAGES: int = 30
    CHAT_EXTRACTION_MAX_SESSION_SECONDS: int = 3600
    # Already-extracted turns sent with each pass as context only.
    CHAT_EXTRACTION_OVERLAP_MESSAGES: int = 6


class BriefingSettings(BaseSettings):
    # Morning briefing (Feature 1.10). "What changed" window: since the last briefing, at most
    # BRIEFING_MAX_LOOKBACK_DAYS back; the first briefing looks back BRIEFING_FIRST_LOOKBACK_HOURS.
    BRIEFING_FIRST_LOOKBACK_HOURS: int = 24
    BRIEFING_MAX_LOOKBACK_DAYS: int = 7
    # Caps on what goes into the one `high` briefing call (decided 2026-10-07: "bound every
    # list"). Open goals reuse GOAL_CONTEXT_MAX_OPEN_GOALS.
    BRIEFING_MAX_CHANGE_RECORDS: int = 20
    BRIEFING_SUMMARY_MAX_CHARS: int = 300
    BRIEFING_MAX_CHANGED_ITEMS: int = 20
    BRIEFING_MAX_CALENDAR_EVENTS: int = 30
    BRIEFING_MAX_OPEN_TASKS: int = 40
    # "Goal activity" = tasks done per open goal in this window (decided 2026-10-07).
    BRIEFING_GOAL_ACTIVITY_DAYS: int = 7
    # Learning inputs (1.10.11). Learned preferences (shared N-60 store) and the newest
    # non-invalidated briefing corrections injected into the briefing prompt — both bounded.
    BRIEFING_PREFERENCES_LIMIT: int = 8
    BRIEFING_CORRECTIONS_LIMIT: int = 10


class NotificationSettings(BaseSettings):
    # Feature 1.13: the Telegram channel is reported unhealthy once this many consecutive send
    # failures pile up on the link (the send job already tracks the count). Surface-only — the
    # channel is never auto-disabled (§1 call 3).
    NOTIFICATION_UNHEALTHY_AFTER_FAILURES: int = 3


class ScouringSettings(BaseSettings):
    # Free-Time Scouring (Feature 1.12). The scan looks ahead this many hours for a free gap of at
    # least SCOURING_MIN_GAP_MINUTES, and offers one task per effort level + Rest (≤4 options). The
    # dedupe reads the user's most recent scouring messages to skip a gap already suggested (no new
    # table). The scan interval itself is the cron in core/worker.py (every 5 min, like the briefing).
    SCOURING_MIN_GAP_MINUTES: int = 30
    SCOURING_LOOKAHEAD_HOURS: int = 12
    SCOURING_MAX_OPTIONS: int = 4
    SCOURING_DEDUPE_LOOKBACK: int = 20


class TaskFieldSettings(BaseSettings):
    # Contextual task-field guess (1.10.12). The one new cap this engine owns: how many of the
    # user's own sticky-flagged tasks are sampled as "how they've rated before" (newest first).
    # The deadline pile, calendar and goal activity reuse the briefing's own caps (the gatherers
    # are imported wholesale from core/briefing/inputs.py).
    TASK_FIELD_GUESS_MAX_RATING_SAMPLES: int = 15


class TelegramSettings(BaseSettings):
    TELEGRAM_BOT_TOKEN: SecretStr = SecretStr("")
    # Set once via setWebhook's secret_token param; echoed back on every inbound request
    # as X-Telegram-Bot-Api-Secret-Token — see api/v1/webhooks_telegram.py.
    TELEGRAM_WEBHOOK_SECRET: SecretStr = SecretStr("")
    # Used only to build the t.me deep link — never sent to Telegram's API.
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_WEBHOOK_URL: str = "http://localhost:8000/api/v1/webhooks/telegram"
    TELEGRAM_LINK_TOKEN_TTL_SECONDS: int = 900
    TELEGRAM_RATE_LIMIT_MAX_MESSAGES: int = 10
    TELEGRAM_RATE_LIMIT_WINDOW_SECONDS: int = 60
    # /chats conversation-navigation page size (B-13, decided 2026-11-19 as X=20, tunable).
    TELEGRAM_NAV_PAGE_SIZE: int = 20


class NotionSettings(BaseSettings):
    NOTION_CLIENT_ID: str = ""
    NOTION_CLIENT_SECRET: SecretStr = SecretStr("")
    NOTION_INTEGRATIONS_REDIRECT_URI: str = "http://localhost:8000/api/v1/integrations/notion/callback"
    # Bootstrapped manually: Notion's own webhook-verification handshake hands us this
    # value once at setup time (see api/v1/webhooks_notion.py) — there is no API to
    # create the subscription, only a dashboard flow. Doubles as the HMAC key for every
    # subsequent signed delivery (Notion doesn't issue a separate webhook secret).
    NOTION_WEBHOOK_VERIFICATION_TOKEN: SecretStr = SecretStr("")
    NOTION_WEBHOOK_URL: str = "http://localhost:8000/api/v1/webhooks/notion"

    # Gates only the daily reconciliation cron, which covers users with the briefing OFF
    # (core/notion/jobs.py::_active_notion_user_ids). Briefing users are re-checked just before
    # each briefing instead — the PRD's just-in-time trigger — with no active-window gate
    # (decided 2026-10-07).
    NOTION_RECONCILIATION_ACTIVE_WINDOW_DAYS: int = 30

    # Edit-path 3-stage gate, stage 2: Hamming distance (of a 64-bit SimHash) at or below
    # this is treated as a non-meaningful edit (typo/formatting) — no LLM call made.
    NOTION_EDIT_SIMHASH_UNCHANGED_THRESHOLD: int = 3
    # Classification context (N-52, 1.10.10): a page longer than this is summarized in the middle
    # (clamp_item), once per edit/page event, and reused across its blocks. Larger than a chat item
    # (CHAT_MAX_ITEM_TOKENS) because a whole Notion page is the unit here.
    NOTION_MAX_PAGE_TOKENS: int = 2000
    # "Insufficient context" resolution against existing goals (edit path only).
    NOTION_GOAL_RESOLUTION_SIMILARITY_THRESHOLD: float = 0.80
    NOTION_GOAL_RESOLUTION_MARGIN: float = 0.05


class Settings(
    AppSettings,
    PostgresSettings,
    CryptSettings,
    FirstUserSettings,
    TestSettings,
    RedisCacheSettings,
    ClientSideCacheSettings,
    RedisQueueSettings,
    EnvironmentSettings,
    CORSSettings,
    FrontendSettings,
    SmtpSettings,
    FileLoggerSettings,
    ConsoleLoggerSettings,
    GoogleOAuthSettings,
    LlmTierSettings,
    MemorySettings,
    TaskSettings,
    GoalSettings,
    GoalHorizonSettings,
    ChatAgentSettings,
    BriefingSettings,
    NotificationSettings,
    ScouringSettings,
    TaskFieldSettings,
    TokenEncryptionSettings,
    GoogleIntegrationSettings,
    GooglePubSubSettings,
    TelegramSettings,
    NotionSettings,
):
    model_config = SettingsConfigDict(
        env_file=os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _smtp_is_set_in_production(self) -> "Settings":
        required = (self.SMTP_HOST, self.SMTP_USER, self.SMTP_PASSWORD.get_secret_value(), self.SMTP_FROM)
        if self.ENVIRONMENT == EnvironmentOption.PRODUCTION and not all(required):
            raise ValueError("SMTP_HOST, SMTP_USER, SMTP_PASSWORD and SMTP_FROM are required in production.")
        return self

    @model_validator(mode="after")
    def _no_wildcard_cors_when_deployed(self) -> "Settings":
        if self.ENVIRONMENT != EnvironmentOption.LOCAL and "*" in self.CORS_ORIGINS:
            raise ValueError("CORS_ORIGINS must not contain '*' outside local.")
        return self


settings = Settings()

# GOOGLE_APPLICATION_CREDENTIALS is read by google-cloud-pubsub straight from os.environ
# via standard ADC (not a Settings field), but pydantic only loads .env into the Settings
# object — nothing else exports it to the process environment. Bridge that gap here.
load_dotenv(settings.model_config["env_file"])  # type: ignore[arg-type]
