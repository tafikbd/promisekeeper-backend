from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    bot_token: str = ""
    database_url: str = "sqlite+aiosqlite:///./promisekeeper.db"
    webapp_url: str = "https://example.com"
    allowed_origin: str = "*"
    cron_secret: str = "change-me"
    webhook_secret: str = "change-me"
    session_ttl_days: int = 7
    max_init_data_age: int = 300
    max_counter_depth: int = 5
    port: int = 8000
    log_level: str = "INFO"
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()
