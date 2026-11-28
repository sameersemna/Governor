"""SQLAlchemy ORM models for Governor's durable PostgreSQL schema."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Float, ForeignKey, Integer, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Upstream(Base):
    __tablename__ = "upstreams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class Model(Base):
    __tablename__ = "models"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    upstream_id: Mapped[int] = mapped_column(ForeignKey("upstreams.id"), nullable=False)
    owned_by: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    family: Mapped[str] = mapped_column(Text, nullable=False)
    cls: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_output: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    declared_caps: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    thinking_levels: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    verified_tools: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_vision: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_search: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_reasoning: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_pdf: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_image_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_audio_input: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_video_input: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    excluded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    excluded_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)


class ProbeResult(Base):
    __tablename__ = "probe_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class HealthEvent(Base):
    __tablename__ = "health_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"), nullable=False)
    from_state: Mapped[str] = mapped_column(Text, nullable=False)
    to_state: Mapped[str] = mapped_column(Text, nullable=False)
    failure: Mapped[str | None] = mapped_column(Text, nullable=True)
    until: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class RequestLog(Base):
    __tablename__ = "request_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    route_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    profile: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    leg_role: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    complexity: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    session_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_json_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    truncated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    client_retry: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class RouteTrace(Base):
    __tablename__ = "route_traces"

    route_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    profile: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    primary_model: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    legs: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class RouteOutcome(Base):
    __tablename__ = "route_outcomes"

    route_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    outcome: Mapped[float] = mapped_column(Float, nullable=False)
    basis: Mapped[str] = mapped_column(Text, nullable=False)
    label_source: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    privacy: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    model_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile: Mapped[str | None] = mapped_column(Text, nullable=True)
    task_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class ShadowEvidence(Base):
    __tablename__ = "shadow_evidence"

    route_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    live_model_id: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_model_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    result_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class ExperimentTransition(Base):
    __tablename__ = "experiment_transitions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    mode: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    from_percent: Mapped[float] = mapped_column(Float, nullable=False)
    to_percent: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    suite_hash: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class EvalResult(Base):
    __tablename__ = "eval_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("eval_runs.id"), nullable=False)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"), nullable=False)
    task_id: Mapped[str] = mapped_column(Text, nullable=False)
    profile: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(Text, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class ScoreSnapshot(Base):
    __tablename__ = "score_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    profile: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(Text, nullable=False)
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    quality: Mapped[float] = mapped_column(Float, nullable=False)
    reliability: Mapped[float] = mapped_column(Float, nullable=False)
    latency: Mapped[float] = mapped_column(Float, nullable=False)
    cost: Mapped[float] = mapped_column(Float, nullable=False)
    total: Mapped[float] = mapped_column(Float, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    prior_version: Mapped[str] = mapped_column(Text, nullable=False, default="v1")
    policy_version: Mapped[str] = mapped_column(Text, nullable=False, default="v1")
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class ModelPriceRow(Base):
    __tablename__ = "model_prices"

    model_id: Mapped[str] = mapped_column(Text, primary_key=True)
    input_usd_per_million: Mapped[float] = mapped_column(Float, nullable=False)
    output_usd_per_million: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class AccountQuotaRow(Base):
    __tablename__ = "account_quotas"

    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    remaining: Mapped[float] = mapped_column(Float, nullable=False)
    limit: Mapped[float] = mapped_column(Float, nullable=False)
    reset_at: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class PaidSpendUsageRow(Base):
    __tablename__ = "paid_spend_usage"

    day: Mapped[str] = mapped_column(Text, primary_key=True)
    usd: Mapped[float] = mapped_column(Float, nullable=False)


class PaidSpendCapRow(Base):
    __tablename__ = "paid_spend_caps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    daily_usd: Mapped[float] = mapped_column(Float, nullable=False)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    approved_by: Mapped[str] = mapped_column(Text, nullable=False)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class SecretLifecycleRow(Base):
    __tablename__ = "secret_lifecycle"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    previous_reference: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    test_status: Mapped[str] = mapped_column(Text, nullable=False)
    last_test_at: Mapped[float] = mapped_column(Float, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
