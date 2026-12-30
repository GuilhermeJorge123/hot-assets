"""Configuração central (variáveis de ambiente / ficheiro .env)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(BASE_DIR / ".env", BASE_DIR.parent / ".env"), extra="ignore")

    # --- Base ---
    app_name: str = "HOT ASSETS AI"
    environment: str = "development"  # development | production | test
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'hotassets.db'}"
    secret_key: str = "change-me-in-production"
    session_days: int = 14
    cookie_secure: bool = False  # True em produção (HTTPS)
    allow_registration: bool = True
    lan_mode: bool = False  # True quando a app aceita ligações de outros aparelhos da rede (ex.: iPhone)
    invite_code: str = ""  # se definido, é obrigatório para criar conta
    frontend_dist: str = str(BASE_DIR.parent / "frontend" / "dist")

    # --- Fornecedores de dados ---
    finnhub_api_key: str = ""
    twelvedata_api_key: str = ""
    enable_finnhub_ws: bool = True
    benchmark_symbol: str = "SPY"
    rss_feeds: str = ""  # lista separada por vírgulas (opcional)

    # --- IA (independente do fornecedor) ---
    llm_provider: str = "gemini"  # gemini | anthropic | openai (qualquer API compatível com OpenAI)
    llm_api_key: str = ""
    llm_model: str = ""  # vazio = modelo recomendado do fornecedor
    llm_base_url: str = ""  # ex.: https://openrouter.ai/api/v1 ou http://localhost:11434/v1
    # IA de reserva: usada automaticamente quando a principal falha ou chega ao limite do dia (por omissão Groq, grátis)
    llm_fallback_provider: str = "groq"
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    llm_fallback_base_url: str = ""
    # Trading 212 (opcional): só para saber que ações existem na corretora e quais se compram em euros
    ha_github_token: str = ""  # opcional: para o vigia correr no GitHub do dono (v2/github.py)
    ha_cloudflare_token: str = ""  # opcional: para o vigia ao segundo correr na Cloudflare do dono (v2/segundo.py)
    t212_api_key: str = ""
    t212_api_secret: str = ""
    llm_max_candidates: int = 20
    llm_timeout_s: int = 90

    # --- Scheduler (segundos / horas) ---
    enable_scheduler: bool = True
    auto_analysis: bool = True  # recolha de notícias + análise automáticas enquanto a app está aberta
    cron_secret: str = ""  # permite disparar jobs por HTTP (cron externo)
    price_interval_s: int = 60
    crypto_interval_s: int = 120  # reserva: os preços cripto chegam em direto pelo WebSocket
    news_interval_min: int = 5
    analysis_interval_min: int = 30
    daily_analysis_hour_utc: int = 13  # análise global diária (antes da abertura de NY)
    evaluation_interval_min: int = 60
    daily_report_hour_utc: int = 22
    weekly_report_weekday: int = 5  # 0=segunda ... 5=sábado
    signal_ttl_hours: int = 48  # sinais mais antigos saem do ranking

    # --- Demo ---
    demo_mode: bool = False

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key) or (self.llm_provider == "openai" and "localhost" in self.llm_base_url)


def _local_secret() -> str:
    """Em desenvolvimento, gera e guarda uma chave aleatória (data/.secret_key) se SECRET_KEY não estiver definida."""
    import secrets

    path = BASE_DIR / "data" / ".secret_key"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    return key


KEY_OVERRIDES = ("finnhub_api_key", "twelvedata_api_key", "llm_api_key", "llm_provider", "llm_model", "llm_base_url",
                 "llm_fallback_api_key", "llm_fallback_model", "t212_api_key", "t212_api_secret")


def keys_file_path() -> Path:
    """Ficheiro onde a página Definições guarda as chaves (num volume persistente em produção)."""
    import os

    return Path(os.environ.get("KEYS_FILE") or BASE_DIR.parent / ".env")


def _apply_keys_file(s: "Settings") -> None:
    """As chaves guardadas pela app prevalecem sobre variáveis de ambiente/segredos do alojamento."""
    path = keys_file_path()
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        k, v = k.strip().lower(), v.strip()
        if k in KEY_OVERRIDES and v:
            setattr(s, k, v)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    _apply_keys_file(s)
    if (not s.secret_key.strip() or s.secret_key == "change-me-in-production") and s.environment != "production":
        s.secret_key = _local_secret()
    return s
