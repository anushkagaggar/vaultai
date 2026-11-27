import os
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


# Force load .env always
load_dotenv()


class Settings(BaseSettings):
    ENV: str
    SECRET_KEY: str
    DATABASE_URL: str
    SYNC_DATABASE_URL: str
    TEST_DATABASE_URL: str | None = None
    GROQ_API_KEY: str


    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env also holds keys read via os.getenv (e.g. QDRANT_*)
    )

    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_ALGORITHM: str = "HS256"



settings = Settings()
