"""Configuration management for WinORune."""


import os
from dotenv import load_dotenv
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings


class Config(BaseSettings):
    """Application configuration."""

    # LiteLLM settings (primary)
    litellm_api_base: str = Field("https://litellm.calmdune-a4eb8421.westus.azurecontainerapps.io", env="LITELLM_API_BASE")
    litellm_api_key: str = Field("", env="LITELLM_API_KEY")
    use_litellm: bool = Field(True, env="USE_LITELLM")

    # Anthropic/Claude settings (fallback)
    anthropic_api_key: str = Field("", env="ANTHROPIC_API_KEY")
    claude_model: str = Field("claude-sonnet-4-5-20250929", env="CLAUDE_MODEL")

    # Google Gemini settings (free alternative)
    gemini_api_key: str = Field("", env="GEMINI_API_KEY")
    gemini_model: str = Field("gemini-1.5-flash", env="GEMINI_MODEL")

    # Groq settings (free alternative - very fast)
    groq_api_key: str = Field("", env="GROQ_API_KEY")
    groq_model: str = Field("openai/gpt-oss-120b", env="GROQ_MODEL")

    # OpenRouter settings (free models available)
    openrouter_api_key: str = Field("", env="OPENROUTER_API_KEY")
    openrouter_model: str = Field("meta-llama/llama-3.1-8b-instruct:free", env="OPENROUTER_MODEL")

    # AI Provider selection: "anthropic", "gemini", "groq", "openrouter"
    ai_provider: str = Field("gemini", env="AI_PROVIDER")

    # Agent settings
    agent_name: str = Field("WinORune Agent", env="AGENT_NAME")
    log_level: str = Field("INFO", env="LOG_LEVEL")

    # MCP integration settings
    mcp_timeout: int = Field(30, env="MCP_TIMEOUT")  # seconds
    mcp_retry_attempts: int = Field(3, env="MCP_RETRY_ATTEMPTS")
    mcp_max_retries: int = Field(3, env="MCP_MAX_RETRIES")
    mcp_retry_delay: float = Field(1.0, env="MCP_RETRY_DELAY")

    # GitHub MCP settings - kept for backward compatibility but not used
    github_token: str | None = Field(None, env="GITHUB_TOKEN")
    github_mcp_server_path: str | None = Field(None, env="GITHUB_MCP_SERVER_PATH")
    github_mcp_host: str = Field("localhost", env="GITHUB_MCP_HOST")
    github_mcp_port: int = Field(8081, env="GITHUB_MCP_PORT")

    # Notion MCP settings
    notion_token: str | None = Field(None, env="NOTION_TOKEN")
    notion_database_id: str | None = Field(None, env="NOTION_DATABASE_ID")
    notion_version: str = Field("2022-06-28", env="NOTION_VERSION")

    # Grafana MCP settings
    grafana_enabled: bool = Field(False, env="GRAFANA_ENABLED")
    grafana_url: str | None = Field(None, env="GRAFANA_URL")
    grafana_api_key: str | None = Field(None, env="GRAFANA_API_KEY")
    grafana_username: str | None = Field(None, env="GRAFANA_USERNAME")
    grafana_password: str | None = Field(None, env="GRAFANA_PASSWORD")
    grafana_mcp_server_path: str = Field("../../mcp-grafana/dist/mcp-grafana", env="GRAFANA_MCP_SERVER_PATH")
    grafana_mcp_host: str = Field("localhost", env="GRAFANA_MCP_HOST")
    grafana_mcp_port: int = Field(8081, env="GRAFANA_MCP_PORT")

    # Alert handling settings
    alert_auto_acknowledge: bool = Field(False, env="ALERT_AUTO_ACKNOWLEDGE")
    alert_priority_threshold: str = Field("high", env="ALERT_PRIORITY_THRESHOLD")

    # Kubernetes settings
    k8s_enabled: bool = Field(True, env="K8S_ENABLED")
    k8s_config_path: str = Field("~/.kube/config", env="K8S_CONFIG_PATH")
    k8s_context: str = Field("default", env="K8S_CONTEXT")
    k8s_namespace: str = Field("default", env="K8S_NAMESPACE")
    k8s_mcp_server_url: str = Field("http://localhost:8080", env="K8S_MCP_SERVER_URL")
    k8s_mcp_command: str = Field("npx -y kubernetes-mcp-server@latest", env="K8S_MCP_COMMAND")
    k8s_enable_destructive_operations: bool = Field(False, env="K8S_ENABLE_DESTRUCTIVE_OPERATIONS")

    # K8s MCP Server settings
    k8s_use_mcp_server: bool = Field(False, env="K8S_USE_MCP_SERVER")
    k8s_mcp_server_path: str = Field("kubernetes-mcp-server", env="K8S_MCP_SERVER_PATH")
    k8s_mcp_server_host: str = Field("localhost", env="K8S_MCP_SERVER_HOST")
    k8s_mcp_server_port: int = Field(8085, env="K8S_MCP_SERVER_PORT")

    # PagerDuty integration settings
    pagerduty_webhook_secret: str | None = Field(None, env="PAGERDUTY_WEBHOOK_SECRET")
    pagerduty_api_key: str | None = Field(None, env="PAGERDUTY_API_KEY")
    pagerduty_enabled: bool = Field(True, env="PAGERDUTY_ENABLED")
    pagerduty_user_email: str = Field("winorune@example.com", env="PAGERDUTY_USER_EMAIL")
    pagerduty_events_integration_key: str | None = Field(None, env=["PAGERDUTY_EVENTS_INTEGRATION_KEY", "PAGERDUTY_INTEGRATION_KEY"])

    # Client error ingest settings (client-side snippet API)
    client_ingest_enabled: bool = Field(True, env="CLIENT_INGEST_ENABLED")
    client_ingest_key: str = Field("", validation_alias=AliasChoices("WINORUNE_CLIENT_INGEST_KEY", "CLIENT_INGEST_KEY"))

    # Slack integration settings
    slack_webhook_url: str | None = Field(None, env="SLACK_WEBHOOK_URL")
    slack_bot_token: str | None = Field(None, env="SLACK_BOT_TOKEN")
    slack_channel: str = Field("#oncall", env="SLACK_CHANNEL")
    slack_channel_id: str | None = Field(None, env="SLACK_CHANNEL_ID")
    slack_enabled: bool = Field(False, env="SLACK_ENABLED")

    # Telegram integration settings
    # Enable/disable Telegram notifications + interactive actions.
    telegram_enabled: bool = Field(False, env="TELEGRAM_ENABLED")
    # Bot token from @BotFather (required to send notifications).
    telegram_bot_token: str | None = Field(None, env="TELEGRAM_BOT_TOKEN")
    # Default chat/channel that receives incident notifications.
    telegram_chat_id: str | None = Field(None, env="TELEGRAM_CHAT_ID")
    # Secret token configured via setWebhook secret_token; Telegram echoes it
    # back in the X-Telegram-Bot-Api-Secret-Token header for verification.
    telegram_webhook_secret: str | None = Field(None, env="TELEGRAM_WEBHOOK_SECRET")
    # Comma-separated allowlist of chat IDs permitted to run actions
    # (acknowledge/resolve/approve/reject). Empty = actions disabled (safe default).
    telegram_authorized_chat_ids: str = Field("", env="TELEGRAM_AUTHORIZED_CHAT_IDS")
    # Base URL of the dashboard, used for "View in dashboard" deep links.
    telegram_dashboard_url: str = Field("http://localhost:3000", env="TELEGRAM_DASHBOARD_URL")
    # Only notify for incidents at or above this severity: low|medium|high|critical.
    telegram_min_severity: str = Field("medium", env="TELEGRAM_MIN_SEVERITY")
    # Telegram Bot API base (overridable for tests/self-hosted gateways).
    telegram_api_base: str = Field("https://api.telegram.org", env="TELEGRAM_API_BASE")

    # AI Agent Master Toggle (env var override - takes precedence over UI toggle)
    # Set to false to completely disable AI analysis on incoming incidents
    ai_agent_enabled: bool = Field(True, env="AI_AGENT_ENABLED")

    # Remediation policy engine (safety)
    # When disabled, ALL remediation actions are refused (read-only diagnostics still run).
    remediation_enabled: bool = Field(True, env="REMEDIATION_ENABLED")
    # Destructive actions (delete non-pod resources, apply arbitrary manifests,
    # exec into pods) are refused unless explicitly enabled here.
    remediation_allow_destructive: bool = Field(False, env="REMEDIATION_ALLOW_DESTRUCTIVE")
    # Comma-separated namespaces the policy engine may target. Anything else is denied.
    remediation_allowed_namespaces: str = Field("default", env="REMEDIATION_ALLOWED_NAMESPACES")
    # Upper bound for scale_deployment replicas (blast-radius guard).
    remediation_max_replicas: int = Field(10, env="REMEDIATION_MAX_REPLICAS")
    # Per-action execution timeout (seconds) enforced by the guarded executor.
    remediation_action_timeout_seconds: int = Field(120, env="REMEDIATION_ACTION_TIMEOUT_SECONDS")
    # Bounded retries for transient failures in the guarded executor.
    remediation_max_retries: int = Field(2, env="REMEDIATION_MAX_RETRIES")
    # Minimum confidence (0-1) required before a non-YOLO mode will execute a mutation.
    remediation_min_confidence: float = Field(0.7, env="REMEDIATION_MIN_CONFIDENCE")

    # API server settings
    api_host: str = Field("0.0.0.0", env="API_HOST")
    api_port: int = Field(8000, env="API_PORT")
    api_reload: bool = Field(False, env="API_RELOAD")
    api_workers: int = Field(1, env="API_WORKERS")
    api_log_level: str = Field("info", env="API_LOG_LEVEL")
    cors_origins: str = Field("http://localhost:3000,http://127.0.0.1:3000", env="CORS_ORIGINS")

    # Webhook settings
    webhook_rate_limit: int = Field(100, env="WEBHOOK_RATE_LIMIT")  # requests per minute
    webhook_allowed_ips: str | None = Field(None, env="WEBHOOK_ALLOWED_IPS")  # comma-separated

    # Database settings
    database_url: str | None = Field(None, env="DATABASE_URL")
    postgres_url: str | None = Field(None, env="POSTGRES_URL")
    neon_database_url: str | None = Field(None, env="NEON_DATABASE_URL")

    # Postgres connection parts (used to build POSTGRES_URL when not provided)
    postgres_host: str | None = Field(None, env="POSTGRES_HOST")
    postgres_port: int = Field(5432, env="POSTGRES_PORT")
    postgres_user: str | None = Field(None, env="POSTGRES_USER")
    postgres_password: str | None = Field(None, env="POSTGRES_PASSWORD")
    postgres_db: str | None = Field(None, env="POSTGRES_DB")

    # Additional settings
    debug: bool = Field(False, env="DEBUG")
    test_mode: bool = Field(False, env="TEST_MODE")
    ai_mode: str = Field("yolo", env="AI_MODE")  # AI operation mode: "plan", "approval", "yolo"
    environment: str = Field("production", env="ENVIRONMENT")
    node_env: str = Field("production", env="NODE_ENV")
    aws_profile: str | None = Field(None, env="AWS_PROFILE")
    aws_default_region: str = Field("us-east-1", env="AWS_DEFAULT_REGION")

    @field_validator("debug", mode="before")
    @classmethod
    def validate_debug(cls, v):
        """Convert DEBUG value to boolean, handling invalid strings like 'release'."""
        if v is None:
            return False
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            v = v.strip().lower()
            if v in ("true", "1", "yes", "on"):
                return True
            if v in ("false", "0", "no", "off", ""):
                return False
            # If it's not a valid boolean string, default to False
            return False
        return bool(v)

    @field_validator("use_litellm", mode="before")
    @classmethod
    def validate_use_litellm(cls, v):
        """Convert USE_LITELLM value to boolean, handling invalid strings."""
        if v is None:
            return True
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            v = v.strip().lower()
            if v in ("true", "1", "yes", "on"):
                return True
            if v in ("false", "0", "no", "off", ""):
                return False
            return True
        return bool(v)

    @model_validator(mode="after")
    def compose_postgres_url(self):
        """Build the Postgres connection URL from individual parts when no URL is configured."""
        if not (self.postgres_url or self.database_url or self.neon_database_url):
            if self.postgres_host and self.postgres_user and self.postgres_db:
                from urllib.parse import quote_plus
                password = quote_plus(self.postgres_password or "", safe="")
                self.postgres_url = (
                    f"postgresql://{self.postgres_user}:{password}"
                    f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
                )
        return self

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "ignore"  # Allow extra fields from environment

    def get(self, key: str, default=None):
        """Get config value by key (for backward compatibility)."""
        return getattr(self, key.lower(), default)


_config: Config | None = None


def get_config() -> Config:
    """Get the application configuration singleton."""
    global _config
    if _config is None:
        # Load environment files in order of preference
        import os

        # First try to load from environment-specific file
        node_env = os.getenv("NODE_ENV", "production")
        env_files = [
            f".env.{node_env}",  # .env.development, .env.local, etc.
            ".env.local",       # Local development
            ".env"              # Default fallback
        ]

        for env_file in env_files:
            if load_dotenv(env_file):
                print(f"Loaded config from {env_file}")
                break
        else:
            # Also try to load default .env
            load_dotenv()

        _config = Config()
    return _config


def reset_config() -> None:
    """Reset the configuration singleton (useful for testing)."""
    global _config
    _config = None
