"""Application configuration using Pydantic Settings."""
import os

# Pydantic AI phones home once a day (version check) and prints a banner. Neither belongs in a local-first server
# that may run offline or on a metered link; opt out before the library is imported anywhere.
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

from pydantic_settings import (
    BaseSettings,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PACTEUS_",
        env_file=".env",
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
        return (
            init_settings,
            EnvSettingsSource(settings_cls, env_prefix="PACTEUS_"),
            EnvSettingsSource(settings_cls, env_prefix="PERSONAL_OS_"),
            dotenv_settings,
            file_secret_settings,
        )

    app_name: str = "Pacteus"
    app_version: str = "0.2.0"
    database_url: str = "postgresql+psycopg://personal_os:personal_os_dev@127.0.0.1:5432/personal_os"
    test_database_url: str = "postgresql+psycopg://personal_os:personal_os_dev@127.0.0.1:5432/personal_os_test"
    redis_url: str | None = None
    llm_provider: str = "pydantic_ai"  # engine: pydantic_ai | openai_compat
    # Which model vendor to use when none has been chosen in Settings: lmstudio | ollama | openai | anthropic | gemini | mistral | openrouter | groq.
    llm_backend: str | None = None
    # API keys for cloud vendors (deployment-friendly alternative to saving them in Settings; env wins over saved).
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    gemini_api_key: str | None = None
    mistral_api_key: str | None = None
    openrouter_api_key: str | None = None
    groq_api_key: str | None = None
    llm_base_url: str = "http://localhost:1234/v1"
    llm_api_key: str = "lm-studio"
    llm_model: str = "qwen3.5-4b"
    llm_reasoning_mode: str = "hybrid"  # hybrid | fast | thinking
    semantic_pipeline_mode: str = "v2"  # legacy | shadow | v2
    chat_engine: str = "agent"  # agent (tool-using loop, app/agent/core) | legacy (fixed extraction pipeline)
    embedding_model: str = "text-embedding-nomic-embed-text-v1.5"
    embedding_dim: int = 768
    llm_timeout_seconds: float = 90.0
    llm_max_tokens_json: int = 1536
    llm_max_tokens_text: int = 1024
    llm_top_k: int = 20
    llm_presence_penalty: float = 1.5
    default_timezone: str = "Asia/Karachi"
    default_currency: str = "PKR"
    urgent_threshold_hours: int = 48
    activitywatch_url: str = "http://localhost:5600"
    screenpipe_url: str = "http://localhost:3030"
    screenpipe_api_key: str | None = None
    # Where the screen assistant looks for your own app integrations (YAML/JSON files). Default: ~/.config/pacteus/integrations
    integrations_dir: str | None = None
    # Where installed MCP extension bundles (.mcpb) are unpacked. Default: ~/.local/share/pacteus/mcp-bundles
    mcp_dir: str | None = None
    temporal_address: str | None = None
    collector_poll_interval_seconds: int = 15
    enable_background_loops: bool = True
    # Shared secret clients must present as `Authorization: Bearer <token>`.
    # Unset = open API (local single-machine use). Always set it when the server is reachable over a network.
    api_token: str | None = None
    # The server normally does not talk to ActivityWatch/Screenpipe: desktop agents push raw
    # payloads to /api/v1/ingest/*. Enable this only when the backend runs on the same machine as the collectors.
    enable_local_collectors: bool = False
    # Directory holding the exported web app (Expo web build). Served at "/" when present.
    web_dir: str | None = None
    cors_origins: list[str] = [
        "http://tauri.localhost",
        "https://tauri.localhost",
        "tauri://localhost",
        "http://127.0.0.1:18421",
        "http://localhost:18421",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


settings = Settings()
