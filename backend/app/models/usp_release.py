"""Immutable delivery and feature-analysis inputs for one release entry."""
from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, Integer, JSON, String, UniqueConstraint

from app.models.base import Base


class DeliveryScope(Base):
    __tablename__ = "usp_release_delivery_scope"
    __table_args__ = (UniqueConstraint("version_key", "handoff_id", name="uq_release_entry"),)

    scope_id = Column(String(32), primary_key=True)
    version_key = Column(String(32), nullable=False)
    version_id = Column(String(100), nullable=False)
    handoff_id = Column(String(32), nullable=False)
    task_id = Column(BigInteger, nullable=False)
    phase_round = Column(Integer, nullable=False)
    source_digest = Column(String(64), nullable=False)
    frozen_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    invalidated_at = Column(DateTime)


class DeliverySource(Base):
    __tablename__ = "usp_release_delivery_source"

    scope_id = Column(String(32), primary_key=True)
    task_id = Column(BigInteger, primary_key=True)
    source_type = Column(String(32), nullable=False)
    original_status = Column(String(32), nullable=False)
    reason = Column(String(32), nullable=False)
    evidence = Column(JSON, nullable=False)


class ReleaseAnalysis(Base):
    __tablename__ = "usp_release_analysis"

    analysis_id = Column(String(32), primary_key=True)
    analysis_revision = Column(Integer, primary_key=True)
    scope_id = Column(String(32), nullable=False)
    version_key = Column(String(32), nullable=False)
    handoff_id = Column(String(32), nullable=False)
    source_digest = Column(String(64), nullable=False)
    baseline_revision = Column(String(64), nullable=False)
    baseline = Column(JSON, nullable=False)
    prompt_version = Column(String(64), nullable=False)


class AnalysisItem(Base):
    __tablename__ = "usp_release_analysis_item"

    analysis_id = Column(String(32), primary_key=True)
    analysis_revision = Column(Integer, primary_key=True)
    item_id = Column(String(64), primary_key=True)
    classification = Column(String(32), nullable=False)
    source_ids = Column(JSON, nullable=False)
    attribution = Column(JSON, nullable=False)
    manual_revision = Column(Integer, nullable=False, default=0)


INPUT_TABLES = (DeliveryScope, DeliverySource, ReleaseAnalysis, AnalysisItem)


class Publication(Base):
    __tablename__ = "usp_release_publication"
    __table_args__ = (
        UniqueConstraint("version_key", "seq", name="uq_release_seq"),
        UniqueConstraint("version_key", "request_id", name="uq_release_request"),
    )

    publication_id = Column(String(32), primary_key=True)
    version_key = Column(String(32), nullable=False)
    version_id = Column(String(100), nullable=False)
    seq = Column(BigInteger, nullable=False)
    request_id = Column(String(64), nullable=False)
    scope_id = Column(String(32), nullable=False)
    analysis_id = Column(String(32), nullable=False)
    analysis_revision = Column(Integer, nullable=False)
    editions = Column(JSON, nullable=False)
    validation = Column(JSON, nullable=False)
    published_by = Column(String(100), nullable=False)
    published_at = Column(DateTime, nullable=False)


class ReconcileJob(Base):
    __tablename__ = "usp_release_reconcile_job"

    publication_id = Column(String(32), primary_key=True)
    status = Column(String(32), nullable=False)
    lease_token = Column(String(32))
    lease_until = Column(DateTime)
    attempts = Column(Integer, nullable=False, default=0)
    retry_at = Column(DateTime)
    error_kind = Column(String(64))
    progress = Column(JSON, nullable=False)


class DecisionLog(Base):
    __tablename__ = "usp_release_decision_log"

    publication_id = Column(String(32), primary_key=True)
    item_id = Column(String(64), primary_key=True)
    decision_rev = Column(Integer, primary_key=True)
    prior_assignment = Column(JSON, nullable=False)
    target_assignment = Column(JSON, nullable=False)
    evidence = Column(JSON, nullable=False)
    reason = Column(String(500), nullable=False)
    operator = Column(String(100), nullable=False)
    result = Column(String(32), nullable=False)
    decided_at = Column(DateTime, nullable=False)


class ActiveChange(Base):
    __tablename__ = "usp_release_active_change"

    version_key = Column(String(32), primary_key=True)
    item_id = Column(String(64), primary_key=True)
    change_id = Column(String(64), nullable=False)
    publication_id = Column(String(32), nullable=False)
    decision_rev = Column(Integer, nullable=False)


class ItemResult(Base):
    __tablename__ = "usp_release_item_result"

    publication_id = Column(String(32), primary_key=True)
    item_id = Column(String(64), primary_key=True)
    status = Column(String(32), nullable=False)
    decision_rev = Column(Integer)
    error_kind = Column(String(64))
    attempts = Column(Integer, nullable=False, default=0)


RELEASE_TABLES = (*INPUT_TABLES, Publication, ReconcileJob, DecisionLog, ActiveChange, ItemResult)
