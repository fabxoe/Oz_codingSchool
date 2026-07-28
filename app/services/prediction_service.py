"""AI 폐렴 예측 업무 로직 계층.

[REQ-PRED-001] 예측 실행 (캐싱 포함)
[REQ-PRED-002] 예측 결과 목록 조회

이번 단계부터 흐름이 바뀐다:
  FastAPI가 결과 채널을 Subscribe한 뒤, 큐에 작업을 등록하고 대기한다.
  Worker는 추론만 하고 DB에 직접 쓰지 않는다 — 결과를 Pub/Sub으로 publish만 한다.
  FastAPI가 그 결과를 받는 시점에 DB에 저장하고 응답한다.

주의: 이 방식은 추론 시간(3.6~5초) 동안 FastAPI가 응답을 보류하므로,
기존 NFR-PRED-002(3초 이내 응답)를 이 엔드포인트에서는 충족하지 못한다.
이번 단계의 아키텍처 요구사항(Subscribe 후 응답)을 우선한 결정이며,
PR에서 이 트레이드오프를 팀에 공유한다.
"""

import asyncio
import json
import time
import uuid

import redis.asyncio as redis
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_client import (
    JOB_TTL_SECONDS,
    QUEUE_KEY,
    acquire_lock,
    job_key,
    lock_key,
    release_lock,
    result_channel,
)
from app.models.ai_analysis_result import AIAnalysisResult
from app.repositories.prediction_repository import PredictionRepository
from shared.task_contract import PredictionTask

# 현재 서비스에서 사용하는 모델 식별자.
# 캐싱 판단(xray_image_id + ai_model)의 기준이 되므로 모델 교체 시 이 값을 바꾼다.
AI_MODEL_NAME = "pneumonia_ensemble_v1"

# 결과를 기다리는 최대 시간. 모델 로딩(최초 1회, 컨테이너 기준 약 4초) +
# 추론(3.6~5초) + 여유를 감안해 넉넉히 잡는다.
SUBSCRIBE_TIMEOUT_SECONDS = 30


class PredictionService:

    # ------------------------------------------------------------
    # 내부 헬퍼
    # ------------------------------------------------------------

    @staticmethod
    async def _ensure_record_exists(db: AsyncSession, record_id: int) -> None:
        record = await PredictionRepository.get_medical_record(db, record_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="존재하지 않는 진료기록입니다.",
            )

    @staticmethod
    def _to_result_dict(result: AIAnalysisResult) -> dict:
        return {
            "id": result.id,
            "record_id": result.record_id,
            "is_pneumonia": result.is_pneumonia,
            "confidence": result.confidence,
            "heatmap_url": result.heatmap_url,
            "ai_model": result.ai_model,
            "created_at": result.created_at,
        }

    @staticmethod
    async def _save_published_result(
        db: AsyncSession,
        redis_client: redis.Redis,
        job_id: str,
        record_id: int,
        xray_image_id: int,
        payload: dict,
    ) -> tuple[dict, int]:
        """Worker가 전달한 결과를 검증하고 DB에 저장한다."""
        if payload.get("status") == "failed":
            await release_lock(
                redis_client,
                xray_image_id,
                AI_MODEL_NAME,
                job_id,
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"예측 실패: {payload.get('error')}",
            )

        saved = await PredictionRepository.create(
            db,
            job_id=job_id,
            record_id=record_id,
            xray_image_id=xray_image_id,
            is_pneumonia=payload["is_pneumonia"],
            confidence=payload["confidence"],
            ai_model=AI_MODEL_NAME,
            heatmap_url=None,
        )
        await release_lock(
            redis_client,
            xray_image_id,
            AI_MODEL_NAME,
            job_id,
        )

        return (
            {
                "status": "done",
                "cached": False,
                "result": PredictionService._to_result_dict(saved),
            },
            status.HTTP_200_OK,
        )

    # ------------------------------------------------------------
    # [REQ-PRED-001] 예측 요청 — 등록 + Subscribe + 응답
    # ------------------------------------------------------------

    @staticmethod
    async def request_prediction(
        db: AsyncSession,
        redis_client: redis.Redis,
        record_id: int,
    ) -> tuple[dict, int]:
        """예측을 요청하고, Worker가 결과를 publish할 때까지 기다렸다가 응답한다.

        흐름:
        1. 진료기록 존재 확인          → 없으면 404
        2. X-ray 이미지 존재 확인      → 없으면 422
        3. 기존 결과 조회              → 있으면 200 + 결과 (추론 안 함)
        4. 진행 중인 작업이 있으면 그 작업의 결과를 같이 기다림 (중복 추론 방지)
        5. 없으면 새 작업의 상태와 락 생성
        6. 결과 채널을 Subscribe
        7. 신규 작업이면 큐에 등록
        8. 결과 수신 → DB 저장 → 200 응답
        """
        # 1
        await PredictionService._ensure_record_exists(db, record_id)

        # 2
        xray = await PredictionRepository.get_latest_xray(db, record_id)
        if xray is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="해당 진료기록에 X-ray 이미지가 없어 예측할 수 없습니다.",
            )

        # 3 — 캐시 히트. 추론 과정을 거치지 않고 저장된 데이터를 응답한다.
        cached = await PredictionRepository.get_cached_result(
            db, xray.id, AI_MODEL_NAME
        )
        if cached is not None:
            return (
                {
                    "status": "done",
                    "cached": True,
                    "result": PredictionService._to_result_dict(cached),
                },
                status.HTTP_200_OK,
            )

        pubsub = None
        subscribed_channel = None
        owns_lock = False
        task_enqueued = False
        task = None

        try:
            # 4 — 같은 X-ray/모델이 이미 처리 중이면, 새 작업을 또 만들지 않고
            #     그 작업의 결과 채널을 같이 구독한다. (중복 추론 방지)
            candidate_job_id = uuid.uuid4().hex
            job_id = ""
            for _ in range(3):
                owns_lock = await acquire_lock(
                    redis_client,
                    xray.id,
                    AI_MODEL_NAME,
                    candidate_job_id,
                )
                if owns_lock:
                    job_id = candidate_job_id
                    break
                existing_job_id = await redis_client.get(
                    lock_key(xray.id, AI_MODEL_NAME)
                )
                if existing_job_id:
                    job_id = existing_job_id
                    break
                # 락 만료와 GET 사이의 아주 짧은 경쟁 구간이면 다시 시도한다.
                await asyncio.sleep(0)

            if not job_id:
                raise redis.RedisError("중복 작업 락을 확인할 수 없습니다.")

            is_new_job = owns_lock
            if is_new_job:
                # 5 — 락을 획득한 요청만 새 작업 상태를 만든다.
                task = PredictionTask.create(
                    job_id=job_id,
                    record_id=record_id,
                    xray_image_id=xray.id,
                    image_url=xray.image_url,
                    ai_model=AI_MODEL_NAME,
                )
                await redis_client.hset(
                    job_key(job_id),
                    mapping={
                        "status": "queued",
                        "record_id": str(record_id),
                        "xray_image_id": str(xray.id),
                        "ai_model": AI_MODEL_NAME,
                        "created_at": task.created_at,
                    },
                )
                await redis_client.expire(job_key(job_id), JOB_TTL_SECONDS)

            # Worker가 결과를 먼저 publish하면 Pub/Sub 메시지가 유실되므로,
            # 작업을 큐에 넣기 전에 구독 완료를 반드시 보장한다.
            pubsub = redis_client.pubsub()
            subscribed_channel = result_channel(job_id)
            await pubsub.subscribe(subscribed_channel)

            if is_new_job:
                assert task is not None
                await redis_client.rpush(
                    QUEUE_KEY,
                    task.to_json(),
                )
                task_enqueued = True

            # 기존 작업은 구독 전에 이미 publish됐을 수 있다. Worker가 Hash에
            # 먼저 저장한 결과를 확인해 Pub/Sub의 비영속성을 보완한다.
            job = await redis_client.hgetall(job_key(job_id))
            stored_payload = job.get("result_payload")
            if stored_payload and job.get("status") in {"done", "failed"}:
                return await PredictionService._save_published_result(
                    db,
                    redis_client,
                    job_id,
                    record_id,
                    xray.id,
                    json.loads(stored_payload),
                )

            deadline = time.monotonic() + SUBSCRIBE_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if message is None:
                    await asyncio.sleep(0)  # 이벤트 루프 양보
                    continue

                payload = json.loads(message["data"])

                # 8 — 결과 수신. 여기서 처음으로 DB에 저장한다.
                return await PredictionService._save_published_result(
                    db,
                    redis_client,
                    job_id,
                    record_id,
                    xray.id,
                    payload,
                )

        except redis.RedisError as error:
            # 큐 등록 전 실패한 신규 요청만 락을 되돌린다. RPUSH 응답이 온 뒤에는
            # Worker가 처리할 수 있으므로 소유권을 유지한다.
            if owns_lock and not task_enqueued:
                try:
                    await release_lock(
                        redis_client,
                        xray.id,
                        AI_MODEL_NAME,
                        candidate_job_id,
                    )
                except redis.RedisError:
                    pass
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="예측 작업 큐에 연결할 수 없습니다.",
            ) from error
        finally:
            if pubsub is not None:
                if subscribed_channel is not None:
                    await pubsub.unsubscribe(subscribed_channel)
                await pubsub.close()

        # 타임아웃: 여기까지 왔다는 건 Worker가 아직 응답을 못 준 것이다.
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="예측 처리 시간이 초과되었습니다. 잠시 후 다시 시도해주세요.",
        )

    # ------------------------------------------------------------
    # [REQ-PRED-002] 예측 결과 목록
    # ------------------------------------------------------------

    @staticmethod
    async def get_list(db: AsyncSession, record_id: int) -> dict:
        await PredictionService._ensure_record_exists(db, record_id)

        image_url = await PredictionRepository.get_latest_xray_url(db, record_id)
        results = await PredictionRepository.get_all_by_record(db, record_id)

        return {
            "record_id": record_id,
            "xray_image_url": image_url,
            "predictions": results,
        }
