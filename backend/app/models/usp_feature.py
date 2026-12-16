"""USP 功能表：长期功能目录、版本变化、来源工单、审核记录与待归类候选。"""

from sqlalchemy import BigInteger, Column, Integer, String, Text, UniqueConstraint

from app.models.base import Base


class UspFeature(Base):
    __tablename__ = "usp_features"

    feature_id = Column(String(64), primary_key=True)
    platform = Column(String(100), nullable=False)
    name = Column(String(120), nullable=False)
    scope = Column(Text, nullable=False, default="")
    implementation_evidence = Column(Text, nullable=False, default="")
    first_release_version = Column(String(100), nullable=True)
    # active：已确认功能；draft：由待归类候选创建，审核通过后才进入功能表
    status = Column(String(16), nullable=False, default="active", server_default="active", index=True)
    created_by = Column(String(64), nullable=False, default="")
    created_at = Column(String(40), nullable=False, default="")
    updated_by = Column(String(64), nullable=False, default="")
    updated_at = Column(String(40), nullable=False, default="")
    __table_args__ = (UniqueConstraint("platform", "name", name="uq_usp_feature_platform_name"),)


class UspFeatureChange(Base):
    __tablename__ = "usp_feature_changes"

    change_id = Column(String(64), primary_key=True)
    version_id = Column(String(100), nullable=False, index=True)
    change_type = Column(String(32), nullable=False)
    summary = Column(String(500), nullable=False)
    review_note = Column(Text, nullable=False, default="")
    approved_by = Column(String(64), nullable=True)
    approved_at = Column(String(40), nullable=True)
    created_by = Column(String(64), nullable=False, default="")
    created_at = Column(String(40), nullable=False, default="")


class UspFeatureChangeFeature(Base):
    __tablename__ = "usp_feature_change_features"

    change_id = Column(String(64), primary_key=True)
    feature_id = Column(String(64), primary_key=True)
    role = Column(String(16), nullable=False, default="primary")


class UspFeatureChangeSource(Base):
    __tablename__ = "usp_feature_change_sources"

    change_id = Column(String(64), primary_key=True)
    source_type = Column(String(32), primary_key=True)
    source_id = Column(String(64), primary_key=True)
    original_status = Column(String(64), nullable=False, default="")
    source_title = Column(Text, nullable=False, default="")
    archive_file = Column(String(255), nullable=False, default="")
    task_id = Column(BigInteger, nullable=True)


class UspFeatureReview(Base):
    __tablename__ = "usp_feature_reviews"

    change_id = Column(String(64), primary_key=True)
    decision = Column(String(16), nullable=False)
    reviewer = Column(String(64), nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    reviewed_at = Column(String(40), nullable=False, default="")


class UspFeatureCandidate(Base):
    __tablename__ = "usp_feature_candidates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    version_id = Column(String(100), nullable=False, index=True)
    source_type = Column(String(32), nullable=False)
    source_id = Column(String(64), nullable=False)
    source_title = Column(Text, nullable=False, default="")
    source_status = Column(String(64), nullable=False, default="")
    platform = Column(String(100), nullable=False, default="")
    # pending：待归类；linked：已关联已有功能；created：已新建功能；ignored：忽略
    status = Column(String(16), nullable=False, default="pending", index=True)
    change_id = Column(String(64), nullable=True)
    feature_id = Column(String(64), nullable=True)
    reason = Column(String(500), nullable=False, default="")
    created_at = Column(String(40), nullable=False, default="")
    handled_by = Column(String(64), nullable=False, default="")
    handled_at = Column(String(40), nullable=False, default="")
    __table_args__ = (
        UniqueConstraint("version_id", "source_type", "source_id", name="uq_usp_feature_candidate_source"),
    )
