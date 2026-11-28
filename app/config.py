from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "budget-categorizer"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./data/budget.db"
    review_confidence_threshold: float = 0.75

    allowed_categories: list[str] = [
        "groceries",
        "dining",
        "transport",
        "subscriptions",
        "utilities_housing",
        "shopping",
        "health_fitness",
        "travel",
        "income_transfer",
        "misc",
    ]
    allowed_buckets: list[str] = [
        "needs",
        "wants",
        "savings_transfers",
    ]


settings = Settings()