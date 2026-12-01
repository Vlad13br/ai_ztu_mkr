from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AIProvider(BaseModel):
    base_url: str
    key: str
    model: str
    price: list[float] | None = None  # USD за 1M токенів: [вхід, вихід]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: str
    allowed_user_ids: list[int] = Field(default_factory=list)
    fernet_key: str
    database_url: str = "sqlite+aiosqlite:///budget.db"
    public_base_url: str = ""
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8080
    timezone: str = "Europe/Kyiv"
    history_months: int = 6
    openai_api_keys: list[str] = Field(default_factory=list)
    openai_model: str = "gpt-5.6-luna"
    ai_providers: list[AIProvider] = Field(default_factory=list)  # пріоритетні, до OPENAI_API_KEYS
    analysis_model: str = "gpt-5"  # сильніша модель для місячного розбору (раз на місяць — можна повільно)

    def ai_chain(self, model: str | None = None) -> list["Provider"]:
        from budget_bot.ai.client import OPENAI_BASE_URL, Provider
        return ([Provider(p.base_url, p.key, p.model, tuple(p.price) if p.price else None) for p in self.ai_providers]
                + [Provider(OPENAI_BASE_URL, k, model or self.openai_model) for k in self.openai_api_keys])
