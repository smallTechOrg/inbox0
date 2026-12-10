"""Application settings — every value comes from the environment / `.env`.

Every setting is ``INBOX0_<NAME>`` (smallTech agent standard § Settings), except ``PORT`` and the LangSmith
``LANGCHAIN_*`` vars, which keep their conventional names. The old ``AGENT_<NAME>`` names are still read as a
fallback for one release (a set ``INBOX0_`` name always wins). Secrets live only in `.env` / Secret Manager;
nothing here carries a real default for a credential.
"""

import getpass
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import AliasChoices, Field, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

#: The settings prefix (agent standard: ``<APP>_<NAME>``).
ENV_PREFIX = "INBOX0_"
#: The pre-standard prefix, read as a fallback for one release.
LEGACY_PREFIX = "AGENT_"
ENV_FILE = ".env"


def _dotenv_values(path: str = ENV_FILE) -> dict[str, str]:
    """``.env`` as a dict with upper-cased keys ({} when there is none). Never logged."""
    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover - python-dotenv ships with pydantic-settings
        return {}
    if not Path(path).is_file():
        return {}
    return {k.upper(): v for k, v in dotenv_values(path).items() if v is not None}


def env_setting(name: str, default: str = "") -> str:
    """A setting read straight from the environment (or ``.env``): ``INBOX0_<name>``, else the legacy
    ``AGENT_<name>``, else ``default``. For the few values read outside :class:`Settings`."""
    file_values: dict[str, str] | None = None
    for key in (ENV_PREFIX + name, LEGACY_PREFIX + name):
        if key in os.environ:
            return os.environ[key]
        if file_values is None:
            file_values = _dotenv_values()
        if key in file_values:
            return file_values[key]
    return default


class _LegacyPrefixSource(PydanticBaseSettingsSource):
    """``AGENT_<FIELD>`` from the environment, then ``.env`` — below every ``INBOX0_`` source (one release).

    Fields with an explicit ``validation_alias`` list their legacy names there instead.
    """

    def __init__(self, settings_cls: type[BaseSettings], env_file: Any = ENV_FILE) -> None:
        super().__init__(settings_cls)
        env = {k.upper(): v for k, v in os.environ.items()}
        file_values: dict[str, str] = {}
        files = env_file if isinstance(env_file, (list, tuple)) else ([env_file] if env_file else [])
        for f in files:
            file_values.update(_dotenv_values(str(f)))
        self._values: dict[str, Any] = {}
        for name, field in settings_cls.model_fields.items():
            if field.validation_alias is not None:
                continue
            key = LEGACY_PREFIX + name.upper()
            if key in env:
                self._values[name] = env[key]
            elif key in file_values:
                self._values[name] = file_values[key]

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return self._values.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._values)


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
        env_prefix=ENV_PREFIX,
        env_file=ENV_FILE,
        case_sensitive=False,
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # INBOX0_ names (process env, then .env) win; the legacy AGENT_ names fill only what is left.
        return (init_settings, env_settings, dotenv_settings, _LegacyPrefixSource(settings_cls, getattr(dotenv_settings, "env_file", ENV_FILE)),
                file_secret_settings)

    # --- Database -------------------------------------------------------
    # Explicit URL wins (Postgres, or a `sqlite:///…` file if someone sets one).
    # Unset: composed from INBOX0_DB_* when INBOX0_DB_HOST is set (hosted: Cloud SQL,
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
    llm_base_url: str = Field(default="", validation_alias=AliasChoices("INBOX0_LLM_BASE_URL"))
    llm_api_key: str = Field(default="", validation_alias=AliasChoices("INBOX0_LLM_API_KEY"))
    llm_model: str = Field(default="", validation_alias=AliasChoices("INBOX0_LLM_MODEL"))
    # Legacy names, read as fallbacks for one release (never written anywhere).
    # Separate fields so an EMPTY earlier alias in `.env` cannot mask a set later one.
    legacy_agent_llm_api_key: str = Field(default="", validation_alias=AliasChoices("AGENT_LLM_API_KEY"))
    legacy_agent_llm_base_url: str = Field(default="", validation_alias=AliasChoices("AGENT_LLM_BASE_URL"))
    legacy_agent_llm_model: str = Field(default="", validation_alias=AliasChoices("AGENT_LLM_MODEL"))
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
    # (spec/architecture.md; INBOX0_LLM_TIMEOUT_SECONDS, default 30s).
    llm_timeout_seconds: float = Field(default=30.0)
    llm_max_retries: int = Field(default=3)
    llm_batch_size: int = Field(default=25, ge=1, le=50)

    # --- Triage run ------------------------------------------------------
    chunk_limit: int = Field(default=50, ge=1, le=200)

    # --- Google OAuth ----------------------------------------------------
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")

    # --- App -------------------------------------------------------------
    # REQUIRED. Declared with an empty default so importing settings never raises a
    # raw pydantic ValidationError dump; the requirement is enforced by
    # `require_secret_key()` below, which fails with a message a human can act on.
    secret_key: str = Field(default="")
    log_level: str = Field(default="INFO")
    # `PORT` is conventionally unprefixed; `INBOX0_PORT` (legacy `AGENT_PORT`) also works.
    port: int = Field(default=8001, validation_alias=AliasChoices("PORT", "INBOX0_PORT", "AGENT_PORT"))
    #: The deployed commit (short SHA), set by deploy/deploy.sh; shown by GET /health. "dev" when unset.
    version: str = Field(default="dev")

    # --- Phase 4 / P13 (spec/architecture.md § New settings) -------------
    public_url: str = Field(default="http://localhost:3000")
    zer0_issuer: str = Field(default="")
    zer0_client_id: str = Field(default="inbox0")
    zer0_client_secret: str = Field(default="")
    zer0_tenant: str = Field(default="")
    #: Comma-separated tenant slugs allowed on MCP; empty = any.
    zer0_tenants: str = Field(default="")
    #: Read-only mode (INBOX0_GMAIL_READ_ONLY): every mailbox is connected with gmail.readonly only and
    #: no Gmail write is ever made — cleaning runs become previews (audited, simulated).
    gmail_read_only: bool = Field(default=False)
    #: Zer0's MCP bearer. ``INBOX0_MCP_TOKEN`` (the agent standard's name) is accepted as the same setting.
    mcp_token_zer0: str = Field(default="")
    mcp_token: str = Field(default="")
    mcp_token_account0: str = Field(default="")
    #: Empty = `<public_url>/api/mailboxes/oauth/callback` (see `mailbox_redirect_uri`).
    google_mailbox_redirect_uri: str = Field(default="")
    #: Tests/gates only: FakeGmailAdapter reads `<dir>/<mailbox>/*.json`.
    gmail_fake_dir: str = Field(default="")

    @model_validator(mode="after")
    def _resolve_database_url(self) -> "Settings":
        """INBOX0_DATABASE_URL > composed INBOX0_DB_* (when INBOX0_DB_HOST set) > local Postgres."""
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
            or self.legacy_agent_llm_api_key.strip()
            or self.legacy_router0_api_key.strip()
        )
        self.llm_base_url = (
            self.llm_base_url.strip()
            or self.legacy_agent_llm_base_url.strip()
            or self.legacy_router0_base_url.strip()
            or DEFAULT_LLM_BASE_URL
        )
        self.llm_model = (
            self.llm_model.strip()
            or self.legacy_agent_llm_model.strip()
            or self.legacy_router0_model.strip()
            or DEFAULT_LLM_MODEL
        )
        self.mcp_token_zer0 = self.mcp_token_zer0.strip() or self.mcp_token.strip()
        self.version = self.version.strip() or "dev"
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
        """`INBOX0_ZER0_TENANTS` split on commas; empty list = any tenant."""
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
        """`sqlite` | `postgresql` (from `INBOX0_DATABASE_URL`)."""
        scheme = self.database_url.split(":", 1)[0].split("+", 1)[0].lower()
        return "postgresql" if scheme in ("postgresql", "postgres") else scheme

    @property
    def has_google_oauth(self) -> bool:
        """Presence-only check for the OAuth client pair."""
        return bool(self.google_client_id.strip()) and bool(self.google_client_secret.strip())


class RuntimeSettings(BaseSettings):
    """Settings that do not use the ``INBOX0_`` prefix."""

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

SECRET_KEY_ENV_VAR = "INBOX0_SECRET_KEY"
LEGACY_SECRET_KEY_ENV_VAR = "AGENT_SECRET_KEY"

#: The one line a human sees when the app refuses to start. It names the variable,
#: says where it goes, and gives the exact command that produces a value. It is a
#: single line on purpose: the server runs under a restart supervisor, so this text
#: is what a reader of a crash-looping log has to be able to act on at a glance.
MISSING_SECRET_KEY_MESSAGE = (
    "FATAL CONFIG ERROR: INBOX0_SECRET_KEY is not set — Zero Inbox refuses to start. "
    "Add INBOX0_SECRET_KEY=<value> to .env (see .env.example), generating the value with: "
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
    """Return ``INBOX0_SECRET_KEY`` or raise :class:`FatalConfigError`.

    The insecure development fallback is deleted — there is no value this returns
    that was not supplied by the operator.
    """
    value = (get_settings().secret_key or "").strip()
    if not value:
        value = (os.environ.get(SECRET_KEY_ENV_VAR, "") or os.environ.get(LEGACY_SECRET_KEY_ENV_VAR, "")).strip()
    if not value:
        raise FatalConfigError(MISSING_SECRET_KEY_MESSAGE)
    return value


# --- Startup refusals (Phase 4) -------------------------------------------

FAKE_GMAIL_ON_HTTPS_MESSAGE = (
    "FATAL CONFIG ERROR: INBOX0_GMAIL_FAKE_DIR is set while INBOX0_PUBLIC_URL is https — "
    "the fake Gmail adapter is for tests/gates only; unset INBOX0_GMAIL_FAKE_DIR and start again."
)


NO_ZER0_ISSUER_MESSAGE = (
    "FATAL CONFIG ERROR: INBOX0_ZER0_ISSUER is not set — sign-in to inbox0 goes only through Zer0, and inbox0 runs "
    "without an issuer only on a developer machine (INBOX0_PUBLIC_URL on http://localhost, 127.0.0.1 or [::1], "
    "and not on Cloud Run). Set INBOX0_ZER0_ISSUER (e.g. https://zer0.smalltech.in) and start again."
)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_developer_machine(public_url: str, environ: "dict[str, str] | None" = None) -> bool:
    """The agent standard's "clearly on a developer machine" (§ Sign-in): the public URL is plain http on a
    loopback host AND the process is not on Cloud Run (``K_SERVICE`` unset). A deploy always has an https public
    URL, and Cloud Run always sets ``K_SERVICE``, so a forgotten setting cannot open a no-login production."""
    env = os.environ if environ is None else environ
    if env.get("K_SERVICE"):
        return False
    try:
        parts = urlsplit((public_url or "").strip())
    except ValueError:
        return False
    return parts.scheme == "http" and (parts.hostname or "").lower() in _LOOPBACK_HOSTS


def refuse_unsafe_config(settings: "Settings | None" = None) -> None:
    """Raise :class:`FatalConfigError` for configurations that must never boot."""
    s = settings or get_settings()
    if s.gmail_fake_dir.strip() and s.public_url.strip().lower().startswith("https"):
        raise FatalConfigError(FAKE_GMAIL_ON_HTTPS_MESSAGE)
    if not s.zer0_enabled and not is_developer_machine(s.public_url):
        raise FatalConfigError(NO_ZER0_ISSUER_MESSAGE)
