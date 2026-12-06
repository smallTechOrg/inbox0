"""Application settings — every value comes from the environment / `.env`.

Env prefix is ``AGENT_`` (except ``PORT`` and the LangSmith ``LANGCHAIN_*`` vars,
which keep their conventional names). Secrets live only in `.env`; nothing here
carries a real default for a credential.
"""

import getpass
from urllib.parse import quote

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_LLM_BASE_URL = "https://api.router0.smalltech.in/v1"
DEFAULT_LLM_MODEL = "claude-haiku-5-5"


def default_local_database_url() -> str:
    """Local dev default: the developer's local Postgres, database ``inbox0``.

    ``postgresql+psycopg://$USER@127.0.0.1:5432/inbox0`` (``createdb inbox0`` once).
    """
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - no login name in a bare container
        user = "postgres"
    return f"postgresql+psycopg://{quote(user, safe='')}@127.0.0.1:5432/inbox0"


def normalize_database_url(url: str) -> str:
    """Pin the psycopg (v3) driver: ``postgres://`` / ``postgresql://`` → ``postgresql+psycopg://``.

    A bare ``postgresql://`` would make SQLAlchemy look for psycopg2, which is not installed.
    """
    for bare in ("postgres://", "postgresql://"):
        if url.startswith(bare):
            return "postgresql+psycopg://" + url[len(bare):]
    return url


def compose_database_url(
    *, host: str, port: int, name: str, user: str, password: str, sslmode: str
) -> str:
    """``postgresql+psycopg://user:pw@host:port/name?sslmode=…`` with the password URL-quoted."""
    auth = quote(user, safe="")
    if password:
        auth += ":" + quote(password, safe="")
    url = f"postgresql+psycopg://{auth}@{host}:{port}/{quote(name, safe='')}"
    if sslmode:
        url += f"?sslmode={quote(sslmode, safe='')}"
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Database -------------------------------------------------------
    # Explicit URL wins (Postgres, or a `sqlite:///…` file if someone sets one).
    # Unset: composed from AGENT_DB_* when AGENT_DB_HOST is set (hosted: Cloud SQL,
    # password from Secret Manager), else the local Postgres default
    # (see `_resolve_database_url`).
    database_url: str = Field(default="")
    db_host: str = Field(default="")
    db_port: int = Field(default=5432)
    db_name: str = Field(default="inbox0")
    db_user: str = Field(default="inbox0_app")
    db_password: str = Field(default="")
    db_sslmode: str = Field(default="require")

    # --- LLM: router0 only (spec/architecture.md § LLM (Phase 4 / P13 change)) ---
    # router0 is smallTech's OpenAI-compatible gateway; it does the provider
    # failover. Empty here = "resolve from the legacy names, then the default"
    # (see `_resolve_llm` below) so an existing `.env` keeps working unedited.
    llm_base_url: str = Field(
        default="", validation_alias=AliasChoices("AGENT_LLM_BASE_URL", "INBOX0_LLM_BASE_URL")
    )
    llm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "AGENT_LLM_API_KEY", "INBOX0_LLM_API_KEY", "AGENT_ROUTER0_API_KEY"
        ),
    )
    llm_model: str = Field(
        default="", validation_alias=AliasChoices("AGENT_LLM_MODEL", "INBOX0_LLM_MODEL")
    )
    # Legacy names, read as fallbacks for one release (never written anywhere).
    # Separate fields so an EMPTY earlier alias in `.env` cannot mask a set later one.
    legacy_inbox0_llm_api_key: str = Field(
        default="", validation_alias=AliasChoices("INBOX0_LLM_API_KEY")
    )
    legacy_router0_api_key: str = Field(
        default="", validation_alias=AliasChoices("AGENT_ROUTER0_API_KEY")
    )
    legacy_router0_base_url: str = Field(
        default="", validation_alias=AliasChoices("AGENT_ROUTER0_BASE_URL")
    )
    legacy_router0_model: str = Field(
        default="", validation_alias=AliasChoices("AGENT_ROUTER0_FALLBACK_MODEL")
    )

    # --- LLM call behaviour ---------------------------------------------
    # Hard per-call timeout — a stalled provider is impossible by construction
    # (spec/architecture.md; AGENT_LLM_TIMEOUT_SECONDS, default 30s).
    llm_timeout_seconds: float = Field(default=30.0)
    llm_max_retries: int = Field(default=3)
    llm_batch_size: int = Field(default=25, ge=1, le=50)

    # --- Triage run ------------------------------------------------------
    chunk_limit: int = Field(default=50, ge=1, le=200)

    # --- Google OAuth ----------------------------------------------------
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")
    google_redirect_uri: str = Field(default="http://localhost:8001/auth/google/callback")

    # --- App -------------------------------------------------------------
    # REQUIRED. Declared with an empty default so importing settings never raises a
    # raw pydantic ValidationError dump; the requirement is enforced by
    # `require_secret_key()` below, which fails with a message a human can act on.
    secret_key: str = Field(default="")
    log_level: str = Field(default="INFO")
    # `PORT` is conventionally unprefixed; `AGENT_PORT` also works.
    port: int = Field(default=8001, validation_alias=AliasChoices("PORT", "AGENT_PORT"))

    # --- Phase 4 / P13 (spec/architecture.md § New settings) -------------
    public_url: str = Field(default="http://localhost:3000")
    zer0_issuer: str = Field(default="")
    zer0_client_id: str = Field(default="inbox0")
    zer0_client_secret: str = Field(default="")
    zer0_tenant: str = Field(default="")
    #: Comma-separated tenant slugs allowed on MCP; empty = any.
    zer0_tenants: str = Field(default="")
    #: Break-glass Google sign-in while Zer0 is on.
    legacy_login: bool = Field(default=False)
    #: Read-only mode (AGENT_GMAIL_READ_ONLY): every mailbox is connected with gmail.readonly only and
    #: no Gmail write is ever made — cleaning runs become previews (audited, simulated).
    gmail_read_only: bool = Field(default=False)
    mcp_token_zer0: str = Field(default="")
    mcp_token_account0: str = Field(default="")
    #: Empty = `<public_url>/api/mailboxes/oauth/callback` (see `mailbox_redirect_uri`).
    google_mailbox_redirect_uri: str = Field(default="")
    #: Tests/gates only: FakeGmailAdapter reads `<dir>/<mailbox>/*.json`.
    gmail_fake_dir: str = Field(default="")

    @model_validator(mode="after")
    def _resolve_database_url(self) -> "Settings":
        """AGENT_DATABASE_URL > composed AGENT_DB_* (when AGENT_DB_HOST set) > local Postgres."""
        explicit = self.database_url.strip()
        if explicit:
            self.database_url = normalize_database_url(explicit)
        elif self.db_host.strip():
            self.database_url = compose_database_url(
                host=self.db_host.strip(),
                port=self.db_port,
                name=self.db_name.strip(),
                user=self.db_user.strip(),
                password=self.db_password,
                sslmode=self.db_sslmode.strip(),
            )
        else:
            self.database_url = default_local_database_url()
        return self

    @model_validator(mode="after")
    def _resolve_llm(self) -> "Settings":
        """New names win; legacy names fill only what the new ones left empty."""
        self.llm_api_key = (
            self.llm_api_key.strip()
            or self.legacy_inbox0_llm_api_key.strip()
            or self.legacy_router0_api_key.strip()
        )
        self.llm_base_url = (
            self.llm_base_url.strip()
            or self.legacy_router0_base_url.strip()
            or DEFAULT_LLM_BASE_URL
        )
        self.llm_model = (
            self.llm_model.strip() or self.legacy_router0_model.strip() or DEFAULT_LLM_MODEL
        )
        return self

    @property
    def has_llm_key(self) -> bool:
        """Presence-only check — never log or expose the key itself."""
        return bool(self.llm_api_key.strip())

    @property
    def zer0_enabled(self) -> bool:
        """Zer0 sign-in is on exactly when an issuer is configured."""
        return bool(self.zer0_issuer.strip())

    @property
    def zer0_tenant_list(self) -> list[str]:
        """`AGENT_ZER0_TENANTS` split on commas; empty list = any tenant."""
        return [t.strip() for t in self.zer0_tenants.split(",") if t.strip()]

    @property
    def mcp_callers(self) -> list[str]:
        """MCP caller names whose bearer token is configured (presence only)."""
        callers: list[str] = []
        if self.mcp_token_zer0.strip():
            callers.append("zer0")
        if self.mcp_token_account0.strip():
            callers.append("account0")
        return callers

    @property
    def mailbox_redirect_uri(self) -> str:
        """Per-mailbox Google consent redirect URI."""
        explicit = self.google_mailbox_redirect_uri.strip()
        if explicit:
            return explicit
        return f"{self.public_url.rstrip('/')}/api/mailboxes/oauth/callback"

    @property
    def db_dialect(self) -> str:
        """`sqlite` | `postgresql` (from `AGENT_DATABASE_URL`)."""
        scheme = self.database_url.split(":", 1)[0].split("+", 1)[0].lower()
        return "postgresql" if scheme in ("postgresql", "postgres") else scheme

    @property
    def has_google_oauth(self) -> bool:
        """Presence-only check for the OAuth client pair."""
        return bool(self.google_client_id.strip()) and bool(self.google_client_secret.strip())


class RuntimeSettings(BaseSettings):
    """Settings that do not use the ``AGENT_`` prefix."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    langchain_tracing_v2: str = Field(default="")
    langchain_api_key: str = Field(default="")
    langchain_project: str = Field(default="zero-inbox-agent")


_settings: Settings | None = None
_runtime_settings: RuntimeSettings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """Drop the cached settings so the next `get_settings()` re-reads env/.env.

    Tests use this (and tests/conftest.py's autouse fixture nulls `_settings`
    directly) so one test's environment never leaks into the next.
    """
    global _settings, _runtime_settings
    _settings = None
    _runtime_settings = None


def get_runtime_settings() -> RuntimeSettings:
    global _runtime_settings
    if _runtime_settings is None:
        _runtime_settings = RuntimeSettings()
    return _runtime_settings


# --- Required secrets ----------------------------------------------------

SECRET_KEY_ENV_VAR = "AGENT_SECRET_KEY"

#: The one line a human sees when the app refuses to start. It names the variable,
#: says where it goes, and gives the exact command that produces a value. It is a
#: single line on purpose: the server runs under a restart supervisor, so this text
#: is what a reader of a crash-looping log has to be able to act on at a glance.
MISSING_SECRET_KEY_MESSAGE = (
    "FATAL CONFIG ERROR: AGENT_SECRET_KEY is not set — Zero Inbox refuses to start. "
    "Add AGENT_SECRET_KEY=<value> to .env (see .env.example), generating the value with: "
    'python -c "import secrets; print(secrets.token_hex(32))". '
    "There is no fallback key: it encrypts stored OAuth refresh tokens and signs session "
    "cookies, and a published constant would make every session forgeable. "
    "Restarting will not fix this — set the variable, then start the server again."
)


class FatalConfigError(RuntimeError):
    """An unrecoverable configuration error. Restarting the process cannot fix it.

    ``exit_code`` is ``os.EX_CONFIG`` (78), the conventional "configuration error"
    status, so a supervisor can distinguish "misconfigured, do not respin" from an
    ordinary crash.
    """

    exit_code = 78  # os.EX_CONFIG


def fatal_config_banner(message: str = MISSING_SECRET_KEY_MESSAGE) -> str:
    """Render ``message`` so it is unmissable at the top of a supervised log."""
    rule = "=" * 78
    return f"\n{rule}\n{message}\n{rule}\n"


def require_secret_key() -> str:
    """Return ``AGENT_SECRET_KEY`` or raise :class:`FatalConfigError`.

    The insecure development fallback is deleted — there is no value this returns
    that was not supplied by the operator.
    """
    import os

    value = (get_settings().secret_key or "").strip()
    if not value:
        value = os.environ.get(SECRET_KEY_ENV_VAR, "").strip()
    if not value:
        raise FatalConfigError(MISSING_SECRET_KEY_MESSAGE)
    return value


# --- Startup refusals (Phase 4) -------------------------------------------

FAKE_GMAIL_ON_HTTPS_MESSAGE = (
    "FATAL CONFIG ERROR: AGENT_GMAIL_FAKE_DIR is set while AGENT_PUBLIC_URL is https — "
    "the fake Gmail adapter is for tests/gates only; unset AGENT_GMAIL_FAKE_DIR and start again."
)


def refuse_unsafe_config(settings: "Settings | None" = None) -> None:
    """Raise :class:`FatalConfigError` for configurations that must never boot."""
    s = settings or get_settings()
    if s.gmail_fake_dir.strip() and s.public_url.strip().lower().startswith("https"):
        raise FatalConfigError(FAKE_GMAIL_ON_HTTPS_MESSAGE)
