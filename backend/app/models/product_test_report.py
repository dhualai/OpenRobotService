from sqlalchemy import Column, DateTime, Index, JSON, String, UniqueConstraint

from app.models.base import Base


class ProductTestReport(Base):
    __tablename__ = "product_test_reports"
    __table_args__ = (
        UniqueConstraint("source_id", "product", "run_id", name="uq_product_test_report_run"),
        Index("ix_product_test_report_version", "product", "version_id", "started_at"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_bin"},
    )

    id = Column(String(32), primary_key=True)
    source_id = Column(String(64), nullable=False)
    source_name = Column(String(200), nullable=False)
    product = Column(String(3), nullable=False)
    version_id = Column(String(100), nullable=False)
    run_id = Column(String(128), nullable=False)
    content_hash = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False)
    started_at = Column(DateTime, nullable=False)
    received_at = Column(DateTime, nullable=False)
    payload = Column(JSON, nullable=False)
    summary = Column(JSON, nullable=False)
    artifacts = Column(JSON, nullable=False)
