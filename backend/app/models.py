"""Modelo de dados. Todas as datas são guardadas em UTC (naive)."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_id() -> str:
    return uuid.uuid4().hex


# ---------------------------------------------------------------- Utilizadores
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    settings: Mapped["UserSettings"] = relationship(back_populates="user", uselist=False, cascade="all, delete-orphan")


class UserSettings(Base):
    __tablename__ = "user_settings"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    base_currency: Mapped[str] = mapped_column(String(3), default="EUR")
    sim_capital: Mapped[float] = mapped_column(Float, default=10000.0)
    sim_cost_bps: Mapped[float] = mapped_column(Float, default=10.0)
    sim_max_positions: Mapped[int] = mapped_column(Integer, default=10)
    prefs: Mapped[dict] = mapped_column(JSON, default=dict)
    user: Mapped[User] = relationship(back_populates="settings")


# ---------------------------------------------------------------- Ativos e preços
class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    asset_type: Mapped[str] = mapped_column(String(16), default="stock")  # stock | crypto | metal | etf
    exchange: Mapped[str] = mapped_column(String(64), default="")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    provider_symbol: Mapped[str] = mapped_column(String(64), default="")  # ex.: BTC-USD na Coinbase
    market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    industry: Mapped[str] = mapped_column(String(128), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_tracked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Quote(Base):
    """Último preço válido (fonte única para dashboard, gráficos e portefólios)."""

    __tablename__ = "quotes"
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    price: Mapped[float] = mapped_column(Float)
    prev_close: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    day_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    day_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    provider_ts: Mapped[datetime] = mapped_column(DateTime)  # hora do preço segundo o fornecedor
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    source: Mapped[str] = mapped_column(String(32))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)


class PriceBar(Base):
    __tablename__ = "price_bars"
    __table_args__ = (UniqueConstraint("asset_id", "interval", "ts", name="uq_bar"), Index("ix_bar_lookup", "asset_id", "interval", "ts"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    interval: Mapped[str] = mapped_column(String(8))  # 5min | 1h | 1day
    ts: Mapped[datetime] = mapped_column(DateTime)  # início da barra (UTC); 1day = 00:00 da data de sessão
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(32))  # fornecedor ou "live" (agregado de cotações)


class FxRate(Base):
    __tablename__ = "fx_rates"
    __table_args__ = (UniqueConstraint("day", "base", "quote", name="uq_fx"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date)
    base: Mapped[str] = mapped_column(String(3))
    quote: Mapped[str] = mapped_column(String(3))
    rate: Mapped[float] = mapped_column(Float)


class SymbolDirectory(Base):
    """Diretório de símbolos válidos (para validar tickers extraídos de notícias)."""

    __tablename__ = "symbol_directory"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    description: Mapped[str] = mapped_column(String(255), default="")
    type: Mapped[str] = mapped_column(String(64), default="")
    exchange: Mapped[str] = mapped_column(String(64), default="")
    currency: Mapped[str] = mapped_column(String(8), default="USD")


# ---------------------------------------------------------------- Notícias e eventos
class NewsEvent(Base):
    """Acontecimento único; várias notícias do mesmo facto apontam para o mesmo evento."""

    __tablename__ = "news_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(Text)
    tokens: Mapped[list] = mapped_column(JSON, default=list)
    tickers: Mapped[list] = mapped_column(JSON, default=list)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    first_published: Mapped[datetime] = mapped_column(DateTime)
    last_published: Mapped[datetime] = mapped_column(DateTime)
    article_count: Mapped[int] = mapped_column(Integer, default=1)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)


class NewsArticle(Base):
    __tablename__ = "news_articles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(Text)
    publisher: Mapped[str] = mapped_column(String(128), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    provider: Mapped[str] = mapped_column(String(32))
    provider_id: Mapped[str] = mapped_column(String(64), default="")
    tickers: Mapped[list] = mapped_column(JSON, default=list)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("news_events.id"), nullable=True, index=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------------------------------------------------------------- Análise e sinais
class Analysis(Base):
    """Resultado bruto (validado) da IA — reutilizado quando o input não muda."""

    __tablename__ = "analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(128))
    output: Mapped[dict] = mapped_column(JSON)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)


class MethodologyVersion(Base):
    __tablename__ = "methodology_versions"
    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    weights: Mapped[dict] = mapped_column(JSON)
    thresholds: Mapped[dict] = mapped_column(JSON)
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(255), default="system")


class Signal(Base):
    """Registo imutável. Uma alteração gera uma nova versão (parent_id)."""

    __tablename__ = "signals"
    __table_args__ = (Index("ix_signal_asset_created", "asset_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    symbol: Mapped[str] = mapped_column(String(32))
    asset_type: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, default=1)
    parent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    signal: Mapped[str] = mapped_column(String(8))  # BUY | SELL | HOLD | WATCH
    score: Mapped[float] = mapped_column(Float)
    rank_score: Mapped[float] = mapped_column(Float)
    direction: Mapped[float] = mapped_column(Float)  # -100..100
    strength: Mapped[float] = mapped_column(Float)
    evidence_quality: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)
    confidence_label: Mapped[str] = mapped_column(String(16))
    horizon: Mapped[str] = mapped_column(String(16), default="short")  # intraday | short | medium
    horizon_days: Mapped[int] = mapped_column(Integer, default=5)
    ref_price: Mapped[float] = mapped_column(Float)
    ref_price_ts: Mapped[datetime] = mapped_column(DateTime)
    ref_price_status: Mapped[str] = mapped_column(String(16))  # realtime | delayed | last_close | stale
    currency: Mapped[str] = mapped_column(String(8))
    components: Mapped[dict] = mapped_column(JSON)
    model_version: Mapped[str] = mapped_column(String(128))
    methodology_version: Mapped[str] = mapped_column(String(32))
    main_reason: Mapped[str] = mapped_column(Text)
    factors: Mapped[list] = mapped_column(JSON)
    risks: Mapped[list] = mapped_column(JSON)
    invalidation: Mapped[list] = mapped_column(JSON)
    conclusion: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list] = mapped_column(JSON)  # snapshot das fontes, com timestamps
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)


class SignalEvaluation(Base):
    __tablename__ = "signal_evaluations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    signal_id: Mapped[str] = mapped_column(ForeignKey("signals.id"), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | evaluated | no_data
    horizon_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    entry_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    entry_ts: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_ts: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    return_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    benchmark_return_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    excess_return_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    category: Mapped[str] = mapped_column(String(16), default="directional")  # directional | stability | catalyst
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)  # correct | incorrect
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    criteria_version: Mapped[str] = mapped_column(String(16), default="eval-1")


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (UniqueConstraint("kind", "period_start", "scope", name="uq_report"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(8))  # daily | weekly
    scope: Mapped[str] = mapped_column(String(40), default="system")  # system | user:<id>
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    metrics: Mapped[dict] = mapped_column(JSON)
    ai_summary: Mapped[str] = mapped_column(Text, default="")
    proposals: Mapped[list] = mapped_column(JSON, default=list)
    model: Mapped[str] = mapped_column(String(128), default="")


# ---------------------------------------------------------------- Portefólio (privado)
class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (Index("ix_tx_user_asset", "user_id", "asset_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    side: Mapped[str] = mapped_column(String(4))  # buy | sell
    quantity: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)  # por unidade, na moeda indicada
    currency: Mapped[str] = mapped_column(String(3))
    fee: Mapped[float] = mapped_column(Float, default=0.0)  # na mesma moeda
    fx_to_base: Mapped[float] = mapped_column(Float, default=1.0)  # 1 unidade de currency = x moeda base
    base_currency: Mapped[str] = mapped_column(String(3))
    executed_at: Mapped[datetime] = mapped_column(DateTime)
    broker: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------------------------------------------------------------- Operação
class ProviderStatus(Base):
    __tablename__ = "provider_status"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    configured: Mapped[bool] = mapped_column(Boolean, default=False)
    last_success: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error_msg: Mapped[str] = mapped_column(Text, default="")
    calls_today: Mapped[int] = mapped_column(Integer, default=0)
    calls_day: Mapped[date | None] = mapped_column(Date, nullable=True)


class JobRun(Base):
    __tablename__ = "job_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job: Mapped[str] = mapped_column(String(48), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")


class AppState(Base):
    __tablename__ = "app_state"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
