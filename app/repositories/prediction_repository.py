"""AI 예측 결과 데이터 접근 계층.

DB 쿼리만 담당한다. 업무 판단(404, 422 등)은 service가 한다.
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_analysis_result import AIAnalysisResult
from app.models.medical_record import MedicalRecord
from app.models.xray_image import XrayImage


class PredictionRepository:

    @staticmethod
    async def get_medical_record(
        db: AsyncSession,
        record_id: int,
    ) -> MedicalRecord | None:
        result = await db.execute(
            select(MedicalRecord).where(MedicalRecord.id == record_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_latest_xray(
        db: AsyncSession,
        record_id: int,
    ) -> XrayImage | None:
        """진료기록에 연결된 가장 최근 X-ray."""
        result = await db.execute(
            select(XrayImage)
            .where(XrayImage.record_id == record_id)
            .order_by(XrayImage.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_latest_xray_url(
        db: AsyncSession,
        record_id: int,
    ) -> str | None:
        xray = await PredictionRepository.get_latest_xray(db, record_id)
        return xray.image_url if xray is not None else None

    @staticmethod
    async def get_cached_result(
        db: AsyncSession,
        xray_image_id: int,
        ai_model: str,
    ) -> AIAnalysisResult | None:
        """[REQ-PRED-001] 같은 이미지 + 같은 모델의 기존 결과를 확인.

        있으면 추론을 다시 하지 않고 저장된 값을 반환한다.
        모델을 교체하면 ai_model 값이 달라지므로 자동으로 새로 추론된다.
        """
        result = await db.execute(
            select(AIAnalysisResult)
            .where(
                AIAnalysisResult.xray_image_id == xray_image_id,
                AIAnalysisResult.ai_model == ai_model,
            )
            .order_by(AIAnalysisResult.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_job_id(
        db: AsyncSession,
        job_id: str,
    ) -> AIAnalysisResult | None:
        result = await db.execute(
            select(AIAnalysisResult).where(AIAnalysisResult.job_id == job_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_id(
        db: AsyncSession,
        result_id: int,
    ) -> AIAnalysisResult | None:
        result = await db.execute(
            select(AIAnalysisResult).where(AIAnalysisResult.id == result_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_all_by_record(
        db: AsyncSession,
        record_id: int,
    ) -> list[AIAnalysisResult]:
        """[REQ-PRED-002] 진료기록의 예측 결과 목록 (최신순)."""
        result = await db.execute(
            select(AIAnalysisResult)
            .where(AIAnalysisResult.record_id == record_id)
            .order_by(AIAnalysisResult.created_at.desc())
        )
        return list(result.scalars().all())

    @staticmethod
    async def create(
        db: AsyncSession,
        job_id: str,
        record_id: int,
        xray_image_id: int,
        is_pneumonia: bool,
        confidence: float,
        ai_model: str,
        heatmap_url: str | None = None,
    ) -> AIAnalysisResult:
        """예측 결과를 저장한다.

        이번 Pub/Sub 아키텍처에서는 Worker가 아니라 FastAPI가
        결과를 받는 시점에 이 메서드를 통해 저장한다.
        """
        result = AIAnalysisResult(
            job_id=job_id,
            record_id=record_id,
            xray_image_id=xray_image_id,
            is_pneumonia=is_pneumonia,
            confidence=Decimal(str(round(confidence, 4))),
            heatmap_url=heatmap_url,
            ai_model=ai_model,
        )
        db.add(result)
        try:
            await db.commit()
            await db.refresh(result)
            return result
        except IntegrityError:
            await db.rollback()
            existing = await PredictionRepository.get_by_job_id(db, job_id)
            if existing is None:
                existing = await PredictionRepository.get_cached_result(
                    db, xray_image_id, ai_model
                )
            if existing is None:
                raise
            return existing
