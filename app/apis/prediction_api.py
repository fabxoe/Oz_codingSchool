"""AI 폐렴 예측 API.

[REQ-PRED-001] 진료기록의 X-ray 이미지로 폐렴 예측을 수행한다.
[REQ-PRED-002] 진료기록의 예측 결과를 목록으로 조회한다.

권한: 승인된 사용자(staff, admin). 승인 대기(pending)는 접근할 수 없다.

추론은 이 프로세스에서 하지 않는다. FastAPI는 Redis 큐에 작업을 등록한 뒤
결과 채널을 Subscribe하며 대기하고, Worker가 추론 후 publish한 결과를
받으면 그때 DB에 저장하고 응답한다.
"""

import redis.asyncio as redis
from fastapi import APIRouter, Depends, Path, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.databases import async_get_db
from app.core.redis_client import get_redis
from app.core.security import require_roles
from app.models.user import Role, User
from app.schemas.prediction import (
    PredictionJobResponse,
    PredictionListResponse,
    PredictionRequestResponse,
)
from app.services.prediction_service import PredictionService

router = APIRouter(prefix="/api/v1", tags=["Predictions"])

# 요구사항의 "사내 의료인, 개발팀, 연구자"는 승인이 끝난 사용자를 뜻한다.
# department 는 승인 시점에 부여되므로 여기서는 승인 여부(role)만 검사한다.
require_approved_user = require_roles(Role.STAFF, Role.ADMIN)


# [REQ-PRED-001] AI 모델을 활용한 폐렴 예측
@router.post(
    "/medical-records/{record_id}/predictions",
    response_model=PredictionRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="폐렴 예측 요청",
    responses={
        200: {"description": "예측 완료(캐시 또는 새 추론 결과)를 응답"},
        202: {"description": "3초 내 미완료, 작업 상태 URL을 응답"},
        422: {"description": "X-ray 이미지가 없어 예측 불가"},
        503: {"description": "신규 작업인데 Redis를 사용할 수 없음"},
    },
)
async def request_prediction(
    response: Response,
    record_id: int = Path(..., ge=1),
    current_user: User = Depends(require_approved_user),
    db: AsyncSession = Depends(async_get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    """예측을 요청한다.

    같은 진료기록에 같은 모델의 결과가 이미 있으면 추론하지 않고 즉시 반환한다.
    새로 추론해야 하면 큐에 작업을 등록하고, 결과 채널을 Subscribe하며
    Worker의 응답을 기다렸다가 DB에 저장한 뒤 반환한다.
    """
    body, status_code = await PredictionService.request_prediction(
        db, redis_client, record_id
    )
    response.status_code = status_code
    return body


@router.get(
    "/predictions/jobs/{job_id}",
    response_model=PredictionJobResponse,
    status_code=status.HTTP_200_OK,
    summary="폐렴 예측 작업 상태 조회",
)
async def get_prediction_job(
    job_id: str = Path(..., min_length=32, max_length=32),
    current_user: User = Depends(require_approved_user),
    db: AsyncSession = Depends(async_get_db),
    redis_client: redis.Redis = Depends(get_redis),
):
    return await PredictionService.get_job(db, redis_client, job_id)


# [REQ-PRED-002] 폐렴 예측 결과 목록 조회
@router.get(
    "/medical-records/{record_id}/predictions",
    response_model=PredictionListResponse,
    status_code=status.HTTP_200_OK,
    summary="폐렴 예측 결과 목록 조회",
)
async def list_predictions(
    record_id: int = Path(..., ge=1),
    current_user: User = Depends(require_approved_user),
    db: AsyncSession = Depends(async_get_db),
):
    """해당 진료기록의 X-ray 이미지와 예측 결과 목록을 최신순으로 반환한다.

    결과가 없으면 predictions 는 빈 배열이며 404가 아니다.
    """
    return await PredictionService.get_list(db, record_id)
