"""USP Release 工作台：历史 Release 来源、发布条目、维护记录与版本溯源。"""

from sqlalchemy import Column, Integer, String, Text

from app.models.base import Base


class UspReleasePlatform(Base):
    __tablename__ = "usp_release_platforms"

    code = Column(String(64), primary_key=True)
    name = Column(String(100), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)


class UspReleaseSourceItem(Base):
    __tablename__ = "usp_release_source_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    product = Column(String(16), nullable=False, default="usp", server_default="usp", index=True)
    source_system = Column(String(32), nullable=False, default="zentao", server_default="zentao")
    version_id = Column(String(100), nullable=False, index=True)
    release_date = Column(String(32), nullable=False, default="")
    source_type = Column(String(32), nullable=False, default="")
    source_id = Column(String(64), nullable=False, index=True)
    source_title = Column(Text, nullable=False)
    source_status = Column(String(64), nullable=False, default="")
    severity = Column(String(64), nullable=False, default="")
    raw_module_label = Column(String(255), nullable=False, default="")
    module = Column(String(255), nullable=False, default="")
    platform_code = Column(String(64), nullable=False, default="unknown", index=True)
    platform_name = Column(String(100), nullable=False, default="未归类")
    modifiers = Column(Text, nullable=False, default="[]")
    db_adapter = Column(String(64), nullable=False, default="")
    deploy_env = Column(String(128), nullable=False, default="")
    fixed_version = Column(String(100), nullable=False, default="")
    found_version = Column(String(100), nullable=False, default="")
    introduced_version = Column(String(100), nullable=False, default="")
    affected_versions = Column(String(255), nullable=False, default="")
    introduced_confidence = Column(String(32), nullable=False, default="unknown")
    introduced_evidence = Column(Text, nullable=False, default="")
    raw_line = Column(Text, nullable=False, default="")
    source_section = Column(String(128), nullable=False, default="")
    source_file = Column(String(255), nullable=False, default="")


class UspReleaseItem(Base):
    __tablename__ = "usp_release_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    product = Column(String(16), nullable=False, default="usp", server_default="usp")
    version_id = Column(String(100), nullable=False, index=True)
    release_date = Column(String(32), nullable=False, default="")
    section = Column(String(64), nullable=False, default="")
    title = Column(Text, nullable=False)
    summary = Column(Text, nullable=False, default="")
    platform_code = Column(String(64), nullable=False, default="unknown", index=True)
    platform_name = Column(String(100), nullable=False, default="未归类")
    module = Column(String(255), nullable=False, default="")
    source_type = Column(String(32), nullable=False, default="")
    source_id = Column(String(64), nullable=False, default="")
    change_type = Column(String(32), nullable=False, default="")
    review_status = Column(String(32), nullable=False, default="imported")


class UspReleaseItemSource(Base):
    __tablename__ = "usp_release_item_sources"

    release_item_id = Column(Integer, primary_key=True)
    source_item_id = Column(Integer, primary_key=True)
    relation = Column(String(32), nullable=False, default="primary")


class UspReleaseDocument(Base):
    __tablename__ = "usp_release_documents"

    version_id = Column(String(100), primary_key=True)
    content = Column(Text, nullable=False, default="")
    tip = Column(Text, nullable=True)
    revision = Column(String(64), nullable=False, default="")
    source = Column(String(32), nullable=False, default="manual")
    updated_by = Column(String(64), nullable=False, default="")
    updated_at = Column(String(64), nullable=False, default="")
