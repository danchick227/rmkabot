from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    BOT_TOKEN: str = ""
    BOT_USERNAME: str = ""

    POSTGRES_DB: str = "telegram_bot"
    POSTGRES_USER: str = "bot"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_HOST: str = "db"
    POSTGRES_PORT: int = 5432

    LLM_API_BASE_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""

    CONTEXT_MESSAGE_LIMIT: int = 20

    # XWiki RAG
    WIKI_ENABLED: bool = True
    WIKI_BASE_URL: str = "https://endurowiki.ru/rest/wikis/xwiki"
    WIKI_SYNC_INTERVAL_SECONDS: int = 900
    WIKI_TOP_K: int = 5
    WIKI_CANDIDATE_K: int = 20
    WIKI_EMBEDDING_BATCH_SIZE: int = 8
    EMBEDDINGS_URL: str = "http://127.0.0.1:8080"
    WIKI_EMBEDDING_DIM: int = 1024
    WIKI_USERNAME: str = ""
    WIKI_PASSWORD: str = ""

    @field_validator("BOT_USERNAME")
    @classmethod
    def strip_at_from_username(cls, value: str) -> str:
        return value.lstrip("@").strip()

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


def get_settings() -> Settings:
    """Create and return a Settings instance."""
    return Settings()
