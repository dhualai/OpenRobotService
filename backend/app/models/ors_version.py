from sqlalchemy import Boolean, Column, JSON, String

from app.models.base import Base


class OrsVersion(Base):
    __tablename__ = "ors_version_settings"

    version_id = Column(String(100), primary_key=True)
    members = Column(JSON(none_as_null=True), nullable=True)
    version_meta = Column(JSON(none_as_null=True), nullable=True)
    document_ids = Column(JSON, nullable=False, default=list)
    members_configured = Column(Boolean, nullable=False, default=False, server_default="0")
    updated_by = Column(String(64), nullable=False)
