"""Result Stream을 소비해 예측 결과를 DB에 멱등 저장한다."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from typing import Any

import redis.asyncio as redis

from app.core.db.databases import AsyncSessionLocal
from app.core.redis_client import (
    JOB_TTL_SECONDS,
    MAX_RESULT_ATTEMPTS,
    RESULT_CLAIM_IDLE_MS,
    RESULT_CONSUMER_GROUP,
    RESULT_DLQ_KEY,
    RESULT_STREAM_KEY,
    ensure_consumer_group,
    job_key,
    lock_key,
    result_channel,
)
from app.repositories.prediction_repository import PredictionRepository
from shared.task_contract import (
    PredictionResultMessage,
    TaskValidationError,
    utc_now_iso,
)

LOCK_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def log(event: str, *, level: str = "info", **fields: Any) -> None:
    print(
        json.dumps(
            {
                "timestamp": utc_now_iso(),
                "level": level,
                "service": "prediction-result-consumer",
                "event": event,
                **fields,
            },
            ensure_ascii=False,
            default=str,
        ),
        flush=True,
    )


class PredictionResultConsumer:
    def __init__(self, redis_client: redis.Redis) -> None:
        self.redis = redis_client
        self.consumer_name = (
            f"{socket.gethostname()}-{os.getpid()}-{id(self):x}"
        )

    async def _delivery_count(self, entry_id: str) -> int:
        pending = await self.redis.xpending_range(
            RESULT_STREAM_KEY,
            RESULT_CONSUMER_GROUP,
            min=entry_id,
            max=entry_id,
            count=1,
        )
        if not pending:
            return 1
        return int(pending[0].get("times_delivered", 1))

    async def _complete(
        self,
        entry_id: str,
        message: PredictionResultMessage,
    ) -> None:
        async with AsyncSessionLocal() as db:
            saved = await PredictionRepository.create(
                db,
                job_id=message.job_id,
                record_id=message.record_id,
                xray_image_id=message.xray_image_id,
                is_pneumonia=message.is_pneumonia,
                confidence=message.confidence,
                ai_model=message.ai_model,
                heatmap_url=None,
            )

        payload = json.dumps(
            {
                "status": "done",
                "job_id": message.job_id,
                "result_id": saved.id,
            }
        )
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.hset(
            job_key(message.job_id),
            mapping={
                "status": "done",
                "result_id": str(saved.id),
                "completed_at": message.completed_at,
            },
        )
        pipeline.expire(job_key(message.job_id), JOB_TTL_SECONDS)
        pipeline.publish(result_channel(message.job_id), payload)
        pipeline.eval(
            LOCK_RELEASE_SCRIPT,
            1,
            lock_key(message.xray_image_id, message.ai_model),
            message.job_id,
        )
        pipeline.xack(RESULT_STREAM_KEY, RESULT_CONSUMER_GROUP, entry_id)
        pipeline.xdel(RESULT_STREAM_KEY, entry_id)
        await pipeline.execute()
        log(
            "result_saved",
            job_id=message.job_id,
            result_id=saved.id,
            stream_id=entry_id,
        )

    async def _move_to_dlq(
        self,
        entry_id: str,
        fields: dict,
        error: Exception,
        *,
        message: PredictionResultMessage | None = None,
    ) -> None:
        failed_at = utc_now_iso()
        dlq_fields = {
            "source_entry_id": entry_id,
            "payload": json.dumps(fields, default=str),
            "error": str(error),
            "failed_at": failed_at,
        }
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.xadd(RESULT_DLQ_KEY, dlq_fields)
        if message is not None:
            pipeline.hset(
                job_key(message.job_id),
                mapping={
                    "status": "failed",
                    "error": f"결과 저장 실패: {error}",
                    "failed_at": failed_at,
                },
            )
            pipeline.expire(job_key(message.job_id), JOB_TTL_SECONDS)
            pipeline.publish(
                result_channel(message.job_id),
                json.dumps(
                    {
                        "status": "failed",
                        "job_id": message.job_id,
                        "error": f"결과 저장 실패: {error}",
                    }
                ),
            )
            pipeline.eval(
                LOCK_RELEASE_SCRIPT,
                1,
                lock_key(message.xray_image_id, message.ai_model),
                message.job_id,
            )
        pipeline.xack(RESULT_STREAM_KEY, RESULT_CONSUMER_GROUP, entry_id)
        pipeline.xdel(RESULT_STREAM_KEY, entry_id)
        await pipeline.execute()
        log(
            "result_moved_to_dlq",
            level="error",
            job_id=message.job_id if message else None,
            stream_id=entry_id,
            error=str(error),
        )

    async def _process_entry(self, entry_id: str, fields: dict) -> None:
        try:
            message = PredictionResultMessage.from_mapping(fields)
        except TaskValidationError as error:
            await self._move_to_dlq(entry_id, fields, error)
            return

        try:
            await self._complete(entry_id, message)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - Pending 재전달을 위해 ACK 금지
            deliveries = await self._delivery_count(entry_id)
            log(
                "result_save_failed",
                level="error",
                job_id=message.job_id,
                stream_id=entry_id,
                attempt=deliveries,
                error=str(error),
            )
            if deliveries >= MAX_RESULT_ATTEMPTS:
                await self._move_to_dlq(
                    entry_id,
                    fields,
                    error,
                    message=message,
                )

    async def _claim_stale(self) -> list[tuple[str, dict]]:
        claimed = await self.redis.xautoclaim(
            RESULT_STREAM_KEY,
            RESULT_CONSUMER_GROUP,
            self.consumer_name,
            min_idle_time=RESULT_CLAIM_IDLE_MS,
            start_id="0-0",
            count=1,
        )
        return list(claimed[1]) if len(claimed) > 1 else []

    async def run(self) -> None:
        while True:
            try:
                await ensure_consumer_group(
                    self.redis,
                    RESULT_STREAM_KEY,
                    RESULT_CONSUMER_GROUP,
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                log("group_create_retry", level="warning", error=str(error))
                await asyncio.sleep(1)

        log(
            "stream_waiting",
            stream=RESULT_STREAM_KEY,
            group=RESULT_CONSUMER_GROUP,
            consumer=self.consumer_name,
        )
        while True:
            try:
                entries = await self._claim_stale()
                if not entries:
                    response = await self.redis.xreadgroup(
                        RESULT_CONSUMER_GROUP,
                        self.consumer_name,
                        streams={RESULT_STREAM_KEY: ">"},
                        count=1,
                        block=5_000,
                    )
                    entries = response[0][1] if response else []
                for entry_id, fields in entries:
                    await self._process_entry(entry_id, fields)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001
                if "NOGROUP" in str(error):
                    try:
                        await ensure_consumer_group(
                            self.redis,
                            RESULT_STREAM_KEY,
                            RESULT_CONSUMER_GROUP,
                        )
                    except redis.RedisError as group_error:
                        log(
                            "group_recreate_failed",
                            level="warning",
                            error=str(group_error),
                        )
                log("stream_read_retry", level="warning", error=str(error))
                await asyncio.sleep(1)
