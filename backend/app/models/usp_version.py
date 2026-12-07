from sqlalchemy import Column, String

from app.models.base import Base


class UspVersionMember(Base):
    __tablename__ = "usp_version_members"

    version_id = Column(String(100), primary_key=True)
    role = Column(String(16), primary_key=True)
    user_id = Column(String(64), primary_key=True)
    updated_by = Column(String(64), nullable=False)
