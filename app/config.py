import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./data/unieval.db")
    host: str = os.getenv("UNIEVAL_HOST", "0.0.0.0")
    port: int = int(os.getenv("UNIEVAL_PORT", "8000"))
    read_only: bool = os.getenv("UNIEVAL_READ_ONLY", "") == "1"


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./data/unieval.db"),
        host=os.getenv("UNIEVAL_HOST", "0.0.0.0"),
        port=int(os.getenv("UNIEVAL_PORT", "8000")),
        read_only=os.getenv("UNIEVAL_READ_ONLY", "") == "1",
    )
