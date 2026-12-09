from sqlalchemy import Boolean, Column, JSON, String

from app.models.base import Base


class UspVersion(Base):
    __tablename__ = "usp_versions"

    version_id = Column(String(100), primary_key=True)
    members = Column(JSON, nullable=False, default=list)
    document_ids = Column(JSON, nullable=False, default=list)
    members_configured = Column(Boolean, nullable=False, default=False, server_default="0")
    updated_by = Column(String(64), nullable=False)
