"""폐렴 예측 요청, 3초 대기, 작업 상태 조회 업무 로직."""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import redis.asyncio as redis
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_client import (
    JOB_TTL_SECONDS,
    TASK_STREAM_KEY,
    acquire_lock,
    job_key,
    lock_key,
    release_lock,
    result_channel,
)
from app.models.ai_analysis_result import AIAnalysisResult
from app.repositories.prediction_repository import PredictionRepository
from shared.task_contract import PredictionTask

AI_MODEL_NAME = "pneumonia_ensemble_v1"
FAST_RESULT_TIMEOUT_SECONDS = 3.0


class PredictionService:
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
    async def _done_response(
        db: AsyncSession,
        job_id: str,
        *,
        cached: bool,
    ) -> tuple[dict, int] | None:
        result = await PredictionRepository.get_by_job_id(db, job_id)
        if result is None:
            return None
        return (
            {
                "status": "done",
                "cached": cached,
                "job_id": job_id,
                "result": PredictionService._to_result_dict(result),
            },
            status.HTTP_200_OK,
        )

    @staticmethod
    def _accepted_response(job_id: str) -> tuple[dict, int]:
        return (
            {
                "status": "queued",
                "cached": False,
                "job_id": job_id,
                "poll_url": f"/api/v1/predictions/jobs/{job_id}",
            },
            status.HTTP_202_ACCEPTED,
        )

    @staticmethod
    def _raise_failed(job: dict) -> None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"예측 실패: {job.get('error', '알 수 없는 오류')}",
        )

    @staticmethod
    async def request_prediction(
        db: AsyncSession,
        redis_client: redis.Redis,
        record_id: int,
    ) -> tuple[dict, int]:
        """캐시는 즉시 반환하고 신규 작업은 최대 3초만 기다린다."""
        await PredictionService._ensure_record_exists(db, record_id)
        xray = await PredictionRepository.get_latest_xray(db, record_id)
        if xray is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="해당 진료기록에 X-ray 이미지가 없어 예측할 수 없습니다.",
            )

        xray_image_id = xray.id
        image_url = xray.image_url
        cached = await PredictionRepository.get_cached_result(
            db,
            xray_image_id,
            AI_MODEL_NAME,
        )
        if cached is not None:
            return (
                {
                    "status": "done",
                    "cached": True,
                    "job_id": cached.job_id,
                    "result": PredictionService._to_result_dict(cached),
                },
                status.HTTP_200_OK,
            )

        # 이후 결과는 별도 Result Consumer가 커밋한다. MySQL REPEATABLE READ에서
        # 새 커밋을 볼 수 있도록 현재 읽기 transaction을 끝낸다.
        await db.rollback()

        pubsub = None
        subscribed_channel = None
        owns_lock = False
        enqueue_started = False
        candidate_job_id = uuid.uuid4().hex
        task = None

        try:
            job_id = ""
            for _ in range(3):
                owns_lock = await acquire_lock(
                    redis_client,
                    xray_image_id,
                    AI_MODEL_NAME,
                    candidate_job_id,
                )
                if owns_lock:
                    job_id = candidate_job_id
                    break
                existing_job_id = await redis_client.get(
                    lock_key(xray_image_id, AI_MODEL_NAME)
                )
                if existing_job_id:
                    job_id = existing_job_id
                    break
                await asyncio.sleep(0)

            if not job_id:
                raise redis.RedisError("중복 작업 락을 확인할 수 없습니다.")

            if owns_lock:
                task = PredictionTask.create(
                    job_id=job_id,
                    record_id=record_id,
                    xray_image_id=xray_image_id,
                    image_url=image_url,
                    ai_model=AI_MODEL_NAME,
                )
                await redis_client.hset(
                    job_key(job_id),
                    mapping={
                        "status": "queued",
                        "record_id": str(record_id),
                        "xray_image_id": str(xray_image_id),
                        "ai_model": AI_MODEL_NAME,
                        "attempt": "1",
                        "created_at": task.created_at,
                    },
                )
                await redis_client.expire(job_key(job_id), JOB_TTL_SECONDS)

            # Pub/Sub은 실시간 응답 최적화일 뿐이며, 영속 결과는 Result Stream이
            # 책임진다. 빠른 결과를 놓치지 않도록 XADD 전에 먼저 구독한다.
            pubsub = redis_client.pubsub()
            subscribed_channel = result_channel(job_id)
            await pubsub.subscribe(subscribed_channel)

            if owns_lock:
                assert task is not None
                enqueue_started = True
                await redis_client.xadd(
                    TASK_STREAM_KEY,
                    task.to_stream_fields(),
                )

            # 기존 작업은 구독 전에 완료됐을 수 있으므로 Hash와 DB를 먼저 본다.
            job = await redis_client.hgetall(job_key(job_id))
            if job.get("status") == "done":
                completed = await PredictionService._done_response(
                    db,
                    job_id,
                    cached=False,
                )
                if completed is not None:
                    return completed
            if job.get("status") == "failed":
                PredictionService._raise_failed(job)

            deadline = time.monotonic() + FAST_RESULT_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                remaining = max(0.0, deadline - time.monotonic())
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=min(0.25, remaining),
                )
                if message is None:
                    await asyncio.sleep(0)
                    continue
                payload = json.loads(message["data"])
                if payload.get("status") == "failed":
                    PredictionService._raise_failed(payload)
                if payload.get("status") != "done":
                    continue
                completed = await PredictionService._done_response(
                    db,
                    job_id,
                    cached=False,
                )
                if completed is not None:
                    return completed

            return PredictionService._accepted_response(job_id)

        except redis.RedisError as error:
            # XADD 호출 전 실패만 안전하게 되돌릴 수 있다. XADD 호출 후 네트워크
            # 오류는 서버 반영 여부가 불명확하므로 락 TTL과 복구 Worker에 맡긴다.
            if owns_lock and not enqueue_started:
                try:
                    await release_lock(
                        redis_client,
                        xray_image_id,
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
                try:
                    if subscribed_channel is not None:
                        await pubsub.unsubscribe(subscribed_channel)
                    await pubsub.aclose()
                except redis.RedisError:
                    pass

    @staticmethod
    async def get_job(
        db: AsyncSession,
        redis_client: redis.Redis,
        job_id: str,
    ) -> dict:
        """재시작과 Pub/Sub 유실에 영향을 받지 않는 폴링 API."""
        try:
            job = await redis_client.hgetall(job_key(job_id))
        except redis.RedisError as error:
            saved = await PredictionRepository.get_by_job_id(db, job_id)
            if saved is not None:
                return {
                    "job_id": job_id,
                    "record_id": saved.record_id,
                    "status": "done",
                    "result": PredictionService._to_result_dict(saved),
                }
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="예측 작업 상태 저장소에 연결할 수 없습니다.",
            ) from error

        if not job:
            saved = await PredictionRepository.get_by_job_id(db, job_id)
            if saved is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="존재하지 않는 예측 작업입니다.",
                )
            return {
                "job_id": job_id,
                "record_id": saved.record_id,
                "status": "done",
                "result": PredictionService._to_result_dict(saved),
            }

        response = {
            "job_id": job_id,
            "record_id": int(job["record_id"]),
            "status": (
                "processing"
                if job["status"] == "inference_done"
                else job["status"]
            ),
            "result": None,
            "error": job.get("error"),
        }
        if job["status"] == "done":
            saved = await PredictionRepository.get_by_job_id(db, job_id)
            if saved is not None:
                response["result"] = PredictionService._to_result_dict(saved)
        return response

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
