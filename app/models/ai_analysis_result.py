from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db.databases import Base

if TYPE_CHECKING:
    from app.models.medical_record import MedicalRecord


class AIAnalysisResult(Base):
    __tablename__ = "ai_analysis_results"
    __table_args__ = (
        UniqueConstraint("xray_image_id", "ai_model", name="uq_ai_result_xray_model"),
        UniqueConstraint("job_id", name="uq_ai_result_job_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("medical_records.id", ondelete="CASCADE"),
        nullable=False,
    )
    xray_image_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("xray_images.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    job_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    is_pneumonia: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # 모델이 반환하는 0.9821 이 Numeric(5,2) 에서는 0.98 로 잘리므로 소수점 4자리로 저장한다.
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    # 요구사항상 Heatmap 은 선택사항이고, 현재 모델은 히트맵을 생성하지 않는다.
    heatmap_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ai_model: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        onupdate=func.now(),
    )

    medical_record: Mapped["MedicalRecord"] = relationship(
        back_populates="ai_analysis_results"
    )
