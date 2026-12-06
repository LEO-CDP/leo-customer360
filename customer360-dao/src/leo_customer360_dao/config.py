"""Application configuration, loaded from environment variables / .env."""

from typing import Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = Field(
        default="development",
        validation_alias=AliasChoices("ENVIRONMENT", "environment"),
    )
    api_version: str = Field(
        default="1.0.0",
        validation_alias=AliasChoices("API_VERSION", "api_version"),
    )

    db_host: str = "localhost"
    db_port: int = 5432
    db_user: str = "postgres"
    db_password: str = "password"
    db_name: str = "customer360"
    db_schema: str = "customer360"

    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle_seconds: int = 1800
    db_pool_pre_ping: bool = True
    db_echo_sql: bool = False

    api_default_page_size: int = 100
    api_max_page_size: int = 1000

    event_query_max_days: int = Field(
        default=180,
        validation_alias=AliasChoices("EVENT_QUERY_MAX_DAYS", "event_query_max_days"),
    )
    # Leave empty for per-source mode: the reader then reads data-tracking-<source_id>
    # buckets, matching the tracking writer's layout. Set only to force single-bucket
    # (Hive-partitioned) mode, which needs the writer to produce that layout.
    event_s3_bucket: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("EVENT_S3_BUCKET", "event_s3_bucket"),
    )
    event_s3_prefix: str = Field(
        default="events",
        validation_alias=AliasChoices("EVENT_RAW_PREFIX", "event_s3_prefix"),
    )
    event_s3_endpoint_url: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "ANALYTICS_S3_ENDPOINT_URL", "S3_ENDPOINT_URL", "event_s3_endpoint_url"
        ),
    )
    event_s3_region: str = Field(
        default="us-east-1",
        validation_alias=AliasChoices("S3_REGION", "event_s3_region"),
    )
    event_s3_access_key_id: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("S3_ACCESS_KEY_ID", "event_s3_access_key_id"),
    )
    event_s3_secret_access_key: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices(
            "S3_SECRET_ACCESS_KEY", "event_s3_secret_access_key"
        ),
    )
    event_s3_session_token: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("S3_SESSION_TOKEN", "event_s3_session_token"),
    )
    event_s3_force_path_style: bool = Field(
        default=False,
        validation_alias=AliasChoices("S3_FORCE_PATH_STYLE", "event_s3_force_path_style"),
    )
    event_s3_verify_ssl: bool = Field(
        default=True,
        validation_alias=AliasChoices("S3_VERIFY_SSL", "event_s3_verify_ssl"),
    )
    event_s3_connect_timeout: float = Field(
        default=3.0,
        validation_alias=AliasChoices("EVENT_S3_CONNECT_TIMEOUT", "event_s3_connect_timeout"),
    )
    event_s3_read_timeout: float = Field(
        default=10.0,
        validation_alias=AliasChoices("EVENT_S3_READ_TIMEOUT", "event_s3_read_timeout"),
    )
    event_s3_max_attempts: int = Field(
        default=2,
        validation_alias=AliasChoices("EVENT_S3_MAX_ATTEMPTS", "event_s3_max_attempts"),
    )
    s3_auto_create_buckets: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "S3_AUTO_CREATE_BUCKETS", "s3_auto_create_buckets"
        ),
    )
    master_profile_s3_bucket: str = Field(
        default="c360-master-profiles",
        validation_alias=AliasChoices(
            "MASTER_PROFILE_S3_BUCKET", "master_profile_s3_bucket"
        ),
    )
    product_import_s3_bucket: str = Field(
        default="c360-product-imports",
        validation_alias=AliasChoices(
            "PRODUCT_IMPORT_S3_BUCKET", "product_import_s3_bucket"
        ),
    )
    content_import_s3_bucket: str = Field(
        default="c360-content-imports",
        validation_alias=AliasChoices(
            "CONTENT_IMPORT_S3_BUCKET", "content_import_s3_bucket"
        ),
    )

    # Segment -> CRM sync engine: profiles are resolved
    # and upserted into crm_* tables in batches this size so a large segment
    # never loads its whole membership into memory at once.
    crm_sync_batch_size: int = Field(
        default=500,
        validation_alias=AliasChoices("CRM_SYNC_BATCH_SIZE", "crm_sync_batch_size"),
    )

    # Dagster webserver GraphQL endpoint (customer360-backend/, `dagster dev` /
    # dagster-webserver deployment) -- shared by every customer360-backend code
    # location. Used to submit job runs asynchronously instead of running
    # long batch work inline inside an HTTP request (see
    # core/utils/dagster_client.py).
    dagster_graphql_host: str = Field(
        default="localhost",
        validation_alias=AliasChoices("DAGSTER_GRAPHQL_HOST", "dagster_graphql_host"),
    )
    dagster_graphql_port: int = Field(
        default=3000,
        validation_alias=AliasChoices("DAGSTER_GRAPHQL_PORT", "dagster_graphql_port"),
    )

    # Per-service job/location/repository names, one triplet per
    # `customer360-backend/<service>/dagster_defs.py` code location registered in
    # `customer360-backend/workspace.yaml`. `repository_name` defaults to
    # `__repository__`, Dagster's auto-generated name for a module-level
    # `Definitions(...)` object (every service here uses that pattern).
    dagster_analytics_job_name: str = Field(
        default="analytics_job",
        validation_alias=AliasChoices("DAGSTER_ANALYTICS_JOB_NAME", "dagster_analytics_job_name"),
    )
    dagster_analytics_location_name: str = Field(
        default="analytics",
        validation_alias=AliasChoices("DAGSTER_ANALYTICS_LOCATION_NAME", "dagster_analytics_location_name"),
    )
    dagster_analytics_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices("DAGSTER_ANALYTICS_REPOSITORY_NAME", "dagster_analytics_repository_name"),
    )

    dagster_identity_resolution_job_name: str = Field(
        default="identity_resolution_job",
        validation_alias=AliasChoices(
            "DAGSTER_IDENTITY_RESOLUTION_JOB_NAME", "dagster_identity_resolution_job_name"
        ),
    )
    dagster_identity_resolution_location_name: str = Field(
        default="identity_resolution",
        validation_alias=AliasChoices(
            "DAGSTER_IDENTITY_RESOLUTION_LOCATION_NAME", "dagster_identity_resolution_location_name"
        ),
    )
    dagster_identity_resolution_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices(
            "DAGSTER_IDENTITY_RESOLUTION_REPOSITORY_NAME", "dagster_identity_resolution_repository_name"
        ),
    )

    dagster_ai_agents_runners_job_name: str = Field(
        default="ai_agents_master_job",
        validation_alias=AliasChoices(
            "DAGSTER_AI_AGENTS_RUNNERS_JOB_NAME",
            "DAGSTER_SCORING_JOB_NAME",
            "dagster_ai_agents_runners_job_name",
            "dagster_scoring_job_name",
        ),
    )
    dagster_ai_agents_runners_location_name: str = Field(
        default="ai_agents_runners",
        validation_alias=AliasChoices(
            "DAGSTER_AI_AGENTS_RUNNERS_LOCATION_NAME",
            "DAGSTER_SCORING_LOCATION_NAME",
            "dagster_ai_agents_runners_location_name",
            "dagster_scoring_location_name",
        ),
    )
    dagster_ai_agents_runners_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices(
            "DAGSTER_AI_AGENTS_RUNNERS_REPOSITORY_NAME",
            "DAGSTER_SCORING_REPOSITORY_NAME",
            "dagster_ai_agents_runners_repository_name",
            "dagster_scoring_repository_name",
        ),
    )

    dagster_segmentation_job_name: str = Field(
        default="segmentation_job",
        validation_alias=AliasChoices("DAGSTER_SEGMENTATION_JOB_NAME", "dagster_segmentation_job_name"),
    )
    dagster_segmentation_location_name: str = Field(
        default="segmentation",
        validation_alias=AliasChoices("DAGSTER_SEGMENTATION_LOCATION_NAME", "dagster_segmentation_location_name"),
    )
    dagster_segmentation_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices("DAGSTER_SEGMENTATION_REPOSITORY_NAME", "dagster_segmentation_repository_name"),
    )

    dagster_data_synch_job_name: str = Field(
        default="data_synch_job",
        validation_alias=AliasChoices("DAGSTER_DATA_SYNCH_JOB_NAME", "dagster_data_synch_job_name"),
    )
    dagster_data_synch_location_name: str = Field(
        default="data_synch",
        validation_alias=AliasChoices("DAGSTER_DATA_SYNCH_LOCATION_NAME", "dagster_data_synch_location_name"),
    )
    dagster_data_synch_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices("DAGSTER_DATA_SYNCH_REPOSITORY_NAME", "dagster_data_synch_repository_name"),
    )
    dagster_product_content_import_job_name: str = Field(
        default="product_content_import_job",
        validation_alias=AliasChoices(
            "DAGSTER_PRODUCT_CONTENT_IMPORT_JOB_NAME",
            "dagster_product_content_import_job_name",
        ),
    )
    dagster_content_item_import_job_name: str = Field(
        default="content_item_import_job",
        validation_alias=AliasChoices(
            "DAGSTER_CONTENT_ITEM_IMPORT_JOB_NAME",
            "dagster_content_item_import_job_name",
        ),
    )

    dagster_email_engine_job_name: str = Field(
        default="email_engine_job",
        validation_alias=AliasChoices("DAGSTER_EMAIL_ENGINE_JOB_NAME", "dagster_email_engine_job_name"),
    )
    dagster_email_engine_location_name: str = Field(
        default="email_engine",
        validation_alias=AliasChoices("DAGSTER_EMAIL_ENGINE_LOCATION_NAME", "dagster_email_engine_location_name"),
    )
    dagster_email_engine_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices("DAGSTER_EMAIL_ENGINE_REPOSITORY_NAME", "dagster_email_engine_repository_name"),
    )

    # --- Email dispatch (SMTP). Mirrors the env the customer360-backend/email_engine
    #     sender reads; here it backs the GET /metadata/smtp health probe. This is
    #     the SYSTEM/env config (email_engine's fallback), not a tenant's
    #     crm_connector_config EMAIL row. 'mock' -> the probe reports 'disabled'.
    email_dispatch_adapter: str = Field(
        default="mock",
        validation_alias=AliasChoices("EMAIL_DISPATCH_ADAPTER", "email_dispatch_adapter"),
    )
    smtp_host: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("SMTP_HOST", "smtp_host")
    )
    smtp_port: int = Field(
        default=587, validation_alias=AliasChoices("SMTP_PORT", "smtp_port")
    )
    smtp_username: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("SMTP_USERNAME", "smtp_username")
    )
    smtp_password: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("SMTP_PASSWORD", "smtp_password")
    )
    smtp_use_tls: bool = Field(
        default=True, validation_alias=AliasChoices("SMTP_USE_TLS", "smtp_use_tls")
    )
    smtp_timeout_seconds: int = Field(
        default=10, validation_alias=AliasChoices("SMTP_TIMEOUT_SECONDS", "smtp_timeout_seconds")
    )
    email_from_address: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("EMAIL_FROM_ADDRESS", "email_from_address")
    )

    dagster_campaign_activation_job_name: str = Field(
        default="campaign_activation_job",
        validation_alias=AliasChoices(
            "DAGSTER_CAMPAIGN_ACTIVATION_JOB_NAME", "dagster_campaign_activation_job_name"
        ),
    )
    dagster_campaign_activation_location_name: str = Field(
        default="campaign_activation",
        validation_alias=AliasChoices(
            "DAGSTER_CAMPAIGN_ACTIVATION_LOCATION_NAME", "dagster_campaign_activation_location_name"
        ),
    )
    dagster_campaign_activation_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices(
            "DAGSTER_CAMPAIGN_ACTIVATION_REPOSITORY_NAME", "dagster_campaign_activation_repository_name"
        ),
    )

    dagster_notification_engine_job_name: str = Field(
        default="notification_engine_job",
        validation_alias=AliasChoices(
            "DAGSTER_NOTIFICATION_ENGINE_JOB_NAME", "dagster_notification_engine_job_name"
        ),
    )
    dagster_notification_engine_location_name: str = Field(
        default="notification_engine",
        validation_alias=AliasChoices(
            "DAGSTER_NOTIFICATION_ENGINE_LOCATION_NAME", "dagster_notification_engine_location_name"
        ),
    )
    dagster_notification_engine_repository_name: str = Field(
        default="__repository__",
        validation_alias=AliasChoices(
            "DAGSTER_NOTIFICATION_ENGINE_REPOSITORY_NAME", "dagster_notification_engine_repository_name"
        ),
    )

    # Redis response cache (see core/cache.py). Disconnected/misconfigured
    # Redis never breaks the API -- it just disables caching (fail open).
    redis_host: str = "localhost"
    redis_port: int = 6580
    redis_db: int = 0
    redis_password: Optional[str] = None
    cache_enabled: bool = True
    cache_ttl_seconds: int = 60

    # SSO/Keycloak settings 
    keycloak_callback_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "KEYCLOAK_CALLBACK_URL", "keycloak_callback_url", "keycloakCallbackUrl"
        ),
    )
    keycloak_client_id: str = Field(
        default="leocdp",
        validation_alias=AliasChoices(
            "KEYCLOAK_CLIENT_ID", "keycloak_client_id", "keycloakClientId"),
    )
    keycloak_client_secret: str = Field(
        default="",
        validation_alias=AliasChoices(
            "KEYCLOAK_CLIENT_SECRET", "keycloak_client_secret", "keycloakClientSecret"
        ),
    )
    keycloak_realm: str = Field(
        default="master",
        validation_alias=AliasChoices(
            "KEYCLOAK_REALM", "keycloak_realm", "keycloakRealm"),
    )
    keycloak_verify_ssl: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "KEYCLOAK_VERIFY_SSL", "keycloak_verify_ssl", "keycloakVerifySSL"),
    )
    sso_login: bool = Field(
        default=False,
        validation_alias=AliasChoices("SSO_LOGIN", "sso_login", "ssoLogin"),
    )
    sso_login_url: str = Field(
        default="",
        validation_alias=AliasChoices(
            "SSO_LOGIN_URL", "sso_login_url", "ssoLoginUrl"),
    )
    # Access-token lifetime the API enforces. MUST match the realm's
    # accessTokenLifespan (deployments/sso/bootstrap-realm.py) -- a value
    # lower than the realm's silently expires tokens Keycloak still considers
    # valid, which logs admins out mid-session.
    keycloak_token_expires_minutes: int = Field(
        default=60,
        ge=1,
        le=1440,
        validation_alias=AliasChoices(
            "KEYCLOAK_TOKEN_EXPIRES_MINUTES",
            "keycloak_token_expires_minutes",
            "SSO_TOKEN_EXPIRES_MINUTES",
            "sso_token_expires_minutes",
        ),
    )

    # Dev-mode login (SSO_LOGIN=false): a single root/super-admin credential
    # pair, not backed by a sys_user row, used only by POST /auth/login so
    # local/dev environments have a way in without standing up Keycloak.
    default_root_username: str = Field(
        default="admin",
        validation_alias=AliasChoices("DEFAULT_ROOT_USERNAME", "default_root_username"),
    )
    default_root_password: str = Field(
        default="",
        validation_alias=AliasChoices("DEFAULT_ROOT_PASSWORD", "default_root_password"),
    )

    # Locally-issued JWT for SSO_LOGIN=false (see core/utils/security.py +
    # POST /auth/login). Lets dev engineers exercise the exact same
    # `Authorization: Bearer <token>` contract used in production instead of
    # only the X-Tenant-Id/X-User-Id header shortcut -- same token shape,
    # just signed locally (HS256) instead of by Keycloak. Never used when
    # SSO_LOGIN=true; change DEV_JWT_SECRET for anything beyond local dev.
    dev_jwt_secret: str = Field(
        default="dev-insecure-secret-change-me-please-32b",
        validation_alias=AliasChoices("DEV_JWT_SECRET", "dev_jwt_secret"),
    )
    dev_jwt_expires_minutes: int = Field(
        default=60,
        ge=1,
        validation_alias=AliasChoices("DEV_JWT_EXPIRES_MINUTES", "dev_jwt_expires_minutes"),
    )

    # Redis-backed brute-force throttling (core/utils/rate_limiter.py) for
    # security-sensitive endpoints (POST /auth/login, failed token
    # validation). Fails open if Redis is unavailable, same as core/cache.py.
    auth_rate_limit_max_attempts: int = Field(
        default=10,
        validation_alias=AliasChoices(
            "C360_AUTH_RATE_LIMIT_MAX_ATTEMPTS",
            "auth_rate_limit_max_attempts",
        ),
    )
    auth_rate_limit_window_seconds: int = Field(
        default=60,
        validation_alias=AliasChoices(
            "C360_AUTH_RATE_LIMIT_WINDOW_SECONDS",
            "auth_rate_limit_window_seconds",
        ),
    )

    # AI-assisted email template authoring (specs/001-ai-email-template-authoring).
    # Provider credentials are read from environment only, never persisted --
    # see that feature's plan.md Constraints.
    crm_email_ai_provider: str = Field(
        default="gemini",
        validation_alias=AliasChoices("CRM_EMAIL_AI_PROVIDER", "crm_email_ai_provider"),
    )
    openai_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("OPENAI_API_KEY", "openai_api_key"),
    )
    openai_model: str = Field(
        default="gpt-5.6-luna",
        validation_alias=AliasChoices("OPENAI_MODEL", "openai_model"),
    )
    gemini_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GEMINI_API_KEY", "gemini_api_key"),
    )
    gemini_model: str = Field(
        default="gemini-2.5-flash",
        validation_alias=AliasChoices("GEMINI_MODEL", "gemini_model"),
    )
    # AI campaign planning now runs in the standalone customer360-agent service;
    # the API calls it over HTTP (see customer360-api/core/ai_client.py).
    agent_service_url: str = Field(
        default="http://localhost:8009",
        validation_alias=AliasChoices("AGENT_SERVICE_URL", "agent_service_url"),
    )
    # Shared bearer token sent to the agent's /plan/* (must match the agent's
    # AGENT_API_TOKEN). Blank = no auth header (local dev / agent auth disabled).
    agent_api_token: str = Field(
        default="",
        validation_alias=AliasChoices("AGENT_API_TOKEN", "agent_api_token"),
    )

    # Docs/support RAG service (tools/docs-vector-search) used by /support/ask. Same env names
    # as the admin frontend's docs proxy.
    docs_search_url: str = Field(
        default="http://127.0.0.1:8001",
        validation_alias=AliasChoices("DOCS_SEARCH_URL", "docs_search_url"),
    )
    docs_internal_secret: str = Field(
        default="",
        validation_alias=AliasChoices("DOCS_INTERNAL_AUTH_SECRET", "DOCS_INTERNAL_SECRET", "docs_internal_secret"),
    )
    docs_search_timeout: float = Field(
        default=120.0,
        validation_alias=AliasChoices("DOCS_SEARCH_TIMEOUT", "docs_search_timeout"),
    )

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def sso_configs(self) -> dict[str, str]:
        return {
            "keycloakCallbackUrl": self.keycloak_callback_url,
            "keycloakClientId": self.keycloak_client_id,
            "keycloakClientSecret": self.keycloak_client_secret,
            "keycloakRealm": self.keycloak_realm,
            "keycloakVerifySSL": str(self.keycloak_verify_ssl).lower(),
            "ssoLogin": str(self.sso_login).lower(),
            "ssoLoginUrl": self.sso_login_url,
            "keycloakTokenExpiresMinutes": str(self.keycloak_token_expires_minutes),
        }


settings = Settings()
