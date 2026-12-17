from sqlalchemy import Boolean, Column, JSON, String

from app.models.base import Base


class UspVersionMember(Base):
    __tablename__ = "usp_version_members"

    version_id = Column(String(100), primary_key=True)
    role = Column(String(16), primary_key=True)
    user_id = Column(String(64), primary_key=True)
    updated_by = Column(String(64), nullable=False)
    default_for = Column(JSON, nullable=True, comment="该成员默认加入的工单类型列表，如 ['requirement', 'fix']")


class UspVersionSettings(Base):
    __tablename__ = "usp_version_settings"

    version_id = Column(String(100), primary_key=True)
    members = Column(JSON(none_as_null=True), nullable=True)
    version_meta = Column(JSON(none_as_null=True), nullable=True)
    document_ids = Column(JSON, nullable=False, default=list)
    members_configured = Column(Boolean, nullable=False, default=False, server_default="0")
    updated_by = Column(String(64), nullable=False)


UspVersion = UspVersionSettings
