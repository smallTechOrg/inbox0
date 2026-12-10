"""Slice db-and-domain — settings surface (src/config/settings.py)."""

import pytest

from config.settings import (
    FAKE_GMAIL_ON_HTTPS_MESSAGE,
    FatalConfigError,
    MISSING_SECRET_KEY_MESSAGE,
    NO_ZER0_ISSUER_MESSAGE,
    env_setting,
    is_developer_machine,
    Settings,
    refuse_unsafe_config,
    require_secret_key,
)


def _clean(monkeypatch) -> None:
    """Strip every INBOX0_* var and .env so defaults are what is under test."""
    import os

    for key in list(os.environ):
        if key.startswith(("INBOX0_", "AGENT_")) or key in ("PORT", "K_SERVICE"):
            monkeypatch.delenv(key, raising=False)


def _settings(monkeypatch, **env) -> Settings:
    _clean(monkeypatch)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


class TestDefaults:
    def test_spec_defaults(self, monkeypatch):
        s = _settings(monkeypatch)
        import getpass

        # Phase 5: local default is the developer's local Postgres, database inbox0.
        assert s.database_url == f"postgresql+psycopg://{getpass.getuser()}@127.0.0.1:5432/inbox0"
        assert s.db_dialect == "postgresql"
        assert s.llm_base_url == "https://api.router0.smalltech.in/v1"
        assert s.llm_model == "claude-haiku-5-5"
        assert s.llm_api_key == ""
        assert s.llm_timeout_seconds == 30.0
        assert s.chunk_limit == 50
        assert s.port == 8001
        assert s.version == "dev"

    def test_presence_checks_are_boolean_only(self, monkeypatch):
        s = _settings(monkeypatch)
        assert s.has_llm_key is False
        assert s.has_google_oauth is False
        s2 = _settings(
            monkeypatch,
            INBOX0_LLM_API_KEY="k",
            INBOX0_GOOGLE_CLIENT_ID="id",
            INBOX0_GOOGLE_CLIENT_SECRET="sec",
        )
        assert s2.has_llm_key is True and s2.has_google_oauth is True


class TestEnvOverrides:
    def test_agent_prefix_is_honoured(self, monkeypatch):
        s = _settings(
            monkeypatch,
            INBOX0_DATABASE_URL="sqlite:///./data/other.db",
            INBOX0_LLM_TIMEOUT_SECONDS="12.5",
        )
        assert s.database_url == "sqlite:///./data/other.db"
        assert s.llm_timeout_seconds == 12.5

    def test_port_accepts_unprefixed_env(self, monkeypatch):
        assert _settings(monkeypatch, PORT="9002").port == 9002
        assert _settings(monkeypatch, INBOX0_PORT="9003").port == 9003


class TestLegacyAgentPrefix:
    """The pre-standard AGENT_ names are read for one release; a set INBOX0_ name always wins."""

    def test_legacy_names_fill_unset_settings(self, monkeypatch):
        s = _settings(monkeypatch, AGENT_ZER0_ISSUER="https://zer0.example", AGENT_LLM_MODEL="m-old",
                      AGENT_LLM_API_KEY="k-old", AGENT_GMAIL_READ_ONLY="true", AGENT_PORT="9100")
        assert s.zer0_issuer == "https://zer0.example"
        assert s.llm_model == "m-old" and s.llm_api_key == "k-old"
        assert s.gmail_read_only is True and s.port == 9100

    def test_new_names_win(self, monkeypatch):
        s = _settings(monkeypatch, AGENT_ZER0_ISSUER="https://old", INBOX0_ZER0_ISSUER="https://new",
                      AGENT_LLM_MODEL="old", INBOX0_LLM_MODEL="new")
        assert s.zer0_issuer == "https://new" and s.llm_model == "new"

    def test_legacy_names_in_env_file(self, monkeypatch, tmp_path):
        _clean(monkeypatch)
        env = tmp_path / ".env"
        env.write_text("AGENT_PUBLIC_URL=http://legacy.example\nINBOX0_ZER0_CLIENT_ID=new-client\n")
        s = Settings(_env_file=str(env))
        assert s.public_url == "http://legacy.example" and s.zer0_client_id == "new-client"

    def test_env_setting_helper(self, monkeypatch, tmp_path):
        _clean(monkeypatch)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AGENT_LLM_MAX_RPM", "10")
        assert env_setting("LLM_MAX_RPM") == "10"
        monkeypatch.setenv("INBOX0_LLM_MAX_RPM", "20")
        assert env_setting("LLM_MAX_RPM") == "20"
        assert env_setting("NOPE", "d") == "d"

    def test_standard_mcp_token_name_is_zer0s_token(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_MCP_TOKEN="t")
        assert s.mcp_token_zer0 == "t" and s.mcp_callers == ["zer0"]

    def test_version(self, monkeypatch):
        assert _settings(monkeypatch, INBOX0_VERSION="3f2c1a9").version == "3f2c1a9"


class TestSecretKey:
    def test_missing_key_is_a_fatal_actionable_error(self, monkeypatch):
        import config.settings as m

        _clean(monkeypatch)
        monkeypatch.setattr(m, "_settings", Settings(_env_file=None))
        with pytest.raises(FatalConfigError) as excinfo:
            require_secret_key()
        message = str(excinfo.value)
        assert message == MISSING_SECRET_KEY_MESSAGE
        assert "INBOX0_SECRET_KEY" in message and ".env" in message
        assert FatalConfigError.exit_code == 78

    def test_present_key_is_returned_never_defaulted(self, monkeypatch):
        import config.settings as m

        _clean(monkeypatch)
        monkeypatch.setenv("INBOX0_SECRET_KEY", "unit-test-secret")
        monkeypatch.setattr(m, "_settings", Settings(_env_file=None, secret_key="unit-test-secret"))
        assert require_secret_key() == "unit-test-secret"


class TestPhase4Settings:
    def test_p13_defaults(self, monkeypatch):
        s = _settings(monkeypatch)
        assert s.public_url == "http://localhost:3000"
        assert s.zer0_issuer == "" and s.zer0_enabled is False
        assert s.zer0_client_id == "inbox0"
        assert s.zer0_client_secret == "" and s.zer0_tenant == ""
        assert s.zer0_tenant_list == []
        assert s.mcp_callers == []
        assert s.gmail_fake_dir == ""
        assert s.mailbox_redirect_uri == "http://localhost:3000/api/mailboxes/oauth/callback"
        assert s.db_dialect == "postgresql"

    def test_p13_env_overrides(self, monkeypatch):
        s = _settings(
            monkeypatch,
            INBOX0_PUBLIC_URL="https://inbox0.example.com/",
            INBOX0_ZER0_ISSUER="https://zer0.example.com",
            INBOX0_ZER0_TENANTS="smalltech, acme ,",
            INBOX0_MCP_TOKEN_ACCOUNT0="tok",
            INBOX0_DATABASE_URL="postgresql+psycopg://localhost/inbox0",
        )
        assert s.zer0_enabled is True
        assert s.zer0_tenant_list == ["smalltech", "acme"]
        assert s.mcp_callers == ["account0"]
        assert s.mailbox_redirect_uri == "https://inbox0.example.com/api/mailboxes/oauth/callback"
        assert s.db_dialect == "postgresql"
        explicit = _settings(monkeypatch, INBOX0_GOOGLE_MAILBOX_REDIRECT_URI="http://x/cb")
        assert explicit.mailbox_redirect_uri == "http://x/cb"

    def test_both_mcp_callers(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_MCP_TOKEN_ZER0="a", INBOX0_MCP_TOKEN_ACCOUNT0="b")
        assert s.mcp_callers == ["zer0", "account0"]

    def test_fake_gmail_on_https_is_refused(self, monkeypatch):
        s = _settings(
            monkeypatch, INBOX0_GMAIL_FAKE_DIR="/tmp/fake", INBOX0_PUBLIC_URL="https://inbox0.example"
        )
        with pytest.raises(FatalConfigError) as excinfo:
            refuse_unsafe_config(s)
        assert str(excinfo.value) == FAKE_GMAIL_ON_HTTPS_MESSAGE
        assert "\n" not in FAKE_GMAIL_ON_HTTPS_MESSAGE

    def test_no_issuer_off_a_developer_machine_is_refused(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_PUBLIC_URL="https://inbox0.example")
        with pytest.raises(FatalConfigError) as excinfo:
            refuse_unsafe_config(s)
        assert str(excinfo.value) == NO_ZER0_ISSUER_MESSAGE
        # Cloud Run sets K_SERVICE: refused even with a localhost public URL
        s = _settings(monkeypatch, K_SERVICE="inbox0")
        with pytest.raises(FatalConfigError):
            refuse_unsafe_config(s)
        # an issuer makes any public URL fine
        refuse_unsafe_config(_settings(monkeypatch, INBOX0_PUBLIC_URL="https://inbox0.example",
                                       INBOX0_ZER0_ISSUER="https://zer0.example"))

    @pytest.mark.parametrize("url,local", [
        ("http://localhost:3000", True), ("http://127.0.0.1:8001", True), ("http://[::1]:3000", True),
        ("https://localhost:3000", False), ("http://inbox0.example", False), ("", False),
    ])
    def test_developer_machine_rule(self, url, local):
        assert is_developer_machine(url, {}) is local
        assert is_developer_machine(url, {"K_SERVICE": "inbox0"}) is False

    def test_fake_gmail_on_http_is_allowed(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_GMAIL_FAKE_DIR="/tmp/fake")
        refuse_unsafe_config(s)  # no raise

    def test_reset_settings_rereads_the_environment(self, monkeypatch):
        import config.settings as m

        _clean(monkeypatch)
        monkeypatch.setenv("INBOX0_PUBLIC_URL", "http://one.example")
        m.reset_settings()
        assert m.get_settings().public_url == "http://one.example"
        monkeypatch.setenv("INBOX0_PUBLIC_URL", "http://two.example")
        assert m.get_settings().public_url == "http://one.example"  # cached
        m.reset_settings()
        assert m.get_settings().public_url == "http://two.example"


class TestDatabaseUrl:
    """Phase 5 (P15): INBOX0_DATABASE_URL > composed INBOX0_DB_* > local Postgres."""

    HOSTED = dict(
        INBOX0_DB_HOST="10.110.112.7",
        INBOX0_DB_PORT="5432",
        INBOX0_DB_NAME="inbox0",
        INBOX0_DB_USER="inbox0_app",
        INBOX0_DB_SSLMODE="require",
    )

    def test_composed_from_db_parts_with_url_quoted_password(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_DB_PASSWORD="p@ss:w/rd%?#", **self.HOSTED)
        assert s.database_url == (
            "postgresql+psycopg://inbox0_app:p%40ss%3Aw%2Frd%25%3F%23@10.110.112.7:5432/inbox0"
            "?sslmode=require"
        )
        assert s.db_dialect == "postgresql"
        from sqlalchemy.engine import make_url

        url = make_url(s.database_url)
        assert url.password == "p@ss:w/rd%?#" and url.host == "10.110.112.7"
        assert url.query["sslmode"] == "require" and url.database == "inbox0"

    def test_explicit_url_wins_over_db_parts(self, monkeypatch):
        s = _settings(
            monkeypatch,
            INBOX0_DATABASE_URL="postgresql+psycopg://me@127.0.0.1/other",
            INBOX0_DB_PASSWORD="x",
            **self.HOSTED,
        )
        assert s.database_url == "postgresql+psycopg://me@127.0.0.1/other"

    def test_explicit_sqlite_url_still_works(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_DATABASE_URL="sqlite:///./zero_inbox.db")
        assert s.database_url == "sqlite:///./zero_inbox.db" and s.db_dialect == "sqlite"

    def test_bare_postgres_scheme_pins_psycopg(self, monkeypatch):
        for raw in ("postgres://u@h/db", "postgresql://u@h/db"):
            s = _settings(monkeypatch, INBOX0_DATABASE_URL=raw)
            assert s.database_url == "postgresql+psycopg://u@h/db"

    def test_db_parts_without_host_fall_back_to_local_default(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_DB_PASSWORD="x", INBOX0_DB_NAME="ignored")
        assert s.database_url.endswith("@127.0.0.1:5432/inbox0")

    def test_empty_password_and_sslmode_are_omitted(self, monkeypatch):
        s = _settings(monkeypatch, INBOX0_DB_HOST="db.internal", INBOX0_DB_SSLMODE="")
        assert s.database_url == "postgresql+psycopg://inbox0_app@db.internal:5432/inbox0"

    def test_bad_port_is_a_validation_error(self, monkeypatch):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            _settings(monkeypatch, INBOX0_DB_HOST="h", INBOX0_DB_PORT="not-a-port")
