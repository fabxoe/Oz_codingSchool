"""Redis Streams Consumer Group 기반 폐렴 예측 Worker."""

from __future__ import annotations

import json
import os
import socket
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import redis

from shared.task_contract import (
    PredictionResultMessage,
    PredictionTask,
    TaskValidationError,
    utc_now_iso,
)
from worker import config
from worker.redis_client import (
    LOCK_RELEASE_SCRIPT,
    create_redis_client,
    ensure_task_consumer_group,
    job_key,
    lock_key,
    result_channel,
)


def log(event: str, *, level: str = "info", **fields: Any) -> None:
    print(
        json.dumps(
            {
                "timestamp": utc_now_iso(),
                "level": level,
                "service": "ai-worker",
                "event": event,
                **fields,
            },
            ensure_ascii=False,
            default=str,
        ),
        flush=True,
    )


def resolve_image_path(image_url: str) -> Path:
    relative = image_url.removeprefix("/media/").lstrip("/")
    return Path(config.MEDIA_ROOT) / relative


class PredictionWorker:
    def __init__(self, *, redis_client=None, predictor=None) -> None:
        self.consumer_name = os.getenv(
            "WORKER_NAME",
            f"{socket.gethostname()}-{os.getpid()}",
        )
        log("redis_connecting", consumer=self.consumer_name)
        self.redis = redis_client or create_redis_client()

        if predictor is None:
            # app/dev 환경에는 수백 MB의 AI 의존성이 없다. 실제 Worker가 모델을
            # 만들 때만 torch 기반 모듈을 import한다.
            from worker.model import PneumoniaEnsemble

            log("model_loading", model=config.AI_MODEL_NAME)
            started = time.perf_counter()
            predictor = PneumoniaEnsemble()
            log(
                "model_loaded",
                model=config.AI_MODEL_NAME,
                elapsed_seconds=round(time.perf_counter() - started, 3),
            )
        self.predictor = predictor
        self.handlers: dict[str, Callable[[PredictionTask], dict[str, object]]] = {
            "predict_pneumonia": self.predict_pneumonia,
        }

    def _update_job(self, job_id: str, **fields: Any) -> None:
        key = job_key(job_id)
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.hset(key, mapping={key: str(value) for key, value in fields.items()})
        pipeline.expire(key, config.JOB_TTL_SECONDS)
        pipeline.execute()

    def predict_pneumonia(self, task: PredictionTask) -> dict[str, object]:
        if task.ai_model != config.AI_MODEL_NAME:
            raise ValueError(f"지원하지 않는 AI 모델입니다: {task.ai_model}")
        image_path = resolve_image_path(task.image_url)
        if not image_path.exists():
            raise FileNotFoundError(f"이미지 파일을 찾을 수 없습니다: {image_path}")
        return self.predictor.predict(image_path)

    def handle(self, task: PredictionTask) -> PredictionResultMessage:
        queued_at = datetime.fromisoformat(task.created_at)
        if queued_at.tzinfo is None:
            queued_at = queued_at.replace(tzinfo=UTC)
        queue_wait_seconds = max(
            0.0,
            (datetime.now(UTC) - queued_at).total_seconds(),
        )
        log(
            "task_started",
            consumer=self.consumer_name,
            job_id=task.job_id,
            task_name=task.task_name,
            record_id=task.record_id,
            xray_image_id=task.xray_image_id,
            ai_model=task.ai_model,
            attempt=task.attempt,
            queue_wait_seconds=round(queue_wait_seconds, 3),
        )
        self._update_job(
            task.job_id,
            status="processing",
            attempt=task.attempt,
            consumer=self.consumer_name,
        )

        handler = self.handlers.get(task.task_name)
        if handler is None:
            raise ValueError(f"등록되지 않은 작업입니다: {task.task_name}")
        started = time.perf_counter()
        result = handler(task)
        inference_seconds = time.perf_counter() - started
        total_seconds = queue_wait_seconds + inference_seconds
        message = PredictionResultMessage.create(
            task=task,
            is_pneumonia=bool(result["is_pneumonia"]),
            confidence=float(result["confidence"]),
            queue_wait_seconds=queue_wait_seconds,
            inference_seconds=inference_seconds,
            total_seconds=total_seconds,
        )
        log(
            "inference_completed",
            job_id=task.job_id,
            is_pneumonia=message.is_pneumonia,
            confidence=round(message.confidence, 4),
            inference_seconds=round(inference_seconds, 3),
            total_seconds=round(total_seconds, 3),
        )
        return message

    def _delivery_count(self, entry_id: str) -> int:
        pending = self.redis.xpending_range(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            min=entry_id,
            max=entry_id,
            count=1,
        )
        if not pending:
            return 1
        return int(pending[0].get("times_delivered", 1))

    def _complete(
        self,
        entry_id: str,
        task: PredictionTask,
        result: PredictionResultMessage,
    ) -> None:
        """Result 기록부터 Task ACK까지 Redis transaction으로 완료한다."""
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.xadd(config.RESULT_STREAM_KEY, result.to_stream_fields())
        pipeline.hset(
            job_key(task.job_id),
            mapping={
                "status": "inference_done",
                "attempt": str(task.attempt),
                "completed_at": result.completed_at,
            },
        )
        pipeline.expire(job_key(task.job_id), config.JOB_TTL_SECONDS)
        pipeline.publish(
            result_channel(task.job_id),
            json.dumps(
                {
                    "status": "inference_done",
                    "job_id": task.job_id,
                }
            ),
        )
        pipeline.xack(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            entry_id,
        )
        pipeline.xdel(config.TASK_STREAM_KEY, entry_id)
        pipeline.execute()
        log("task_completed", job_id=task.job_id, stream_id=entry_id)

    def _retry_or_dlq(
        self,
        entry_id: str,
        task: PredictionTask,
        error: Exception,
    ) -> None:
        if task.attempt < config.MAX_TASK_ATTEMPTS:
            backoff_seconds = config.TASK_BACKOFF_SECONDS[task.attempt - 1]
            self._update_job(
                task.job_id,
                status="retrying",
                attempt=task.attempt,
                next_attempt=task.attempt + 1,
                error=str(error),
            )
            log(
                "task_retry_scheduled",
                level="warning",
                job_id=task.job_id,
                attempt=task.attempt,
                backoff_seconds=backoff_seconds,
                error=str(error),
            )
            time.sleep(backoff_seconds)
            retry_task = task.with_attempt(task.attempt + 1)
            pipeline = self.redis.pipeline(transaction=True)
            pipeline.xadd(
                config.TASK_STREAM_KEY,
                retry_task.to_stream_fields(),
            )
            pipeline.xack(
                config.TASK_STREAM_KEY,
                config.TASK_CONSUMER_GROUP,
                entry_id,
            )
            pipeline.xdel(config.TASK_STREAM_KEY, entry_id)
            pipeline.execute()
            return

        backoff_seconds = config.TASK_BACKOFF_SECONDS[task.attempt - 1]
        log(
            "task_dlq_scheduled",
            level="warning",
            job_id=task.job_id,
            attempt=task.attempt,
            backoff_seconds=backoff_seconds,
        )
        time.sleep(backoff_seconds)
        failed_at = utc_now_iso()
        dlq_fields = {
            **task.to_stream_fields(),
            "source_entry_id": entry_id,
            "error": str(error),
            "failed_at": failed_at,
        }
        failure_payload = json.dumps(
            {
                "status": "failed",
                "job_id": task.job_id,
                "error": str(error),
            }
        )
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.xadd(config.TASK_DLQ_KEY, dlq_fields)
        pipeline.hset(
            job_key(task.job_id),
            mapping={
                "status": "failed",
                "attempt": str(task.attempt),
                "error": str(error),
                "failed_at": failed_at,
            },
        )
        pipeline.expire(job_key(task.job_id), config.JOB_TTL_SECONDS)
        pipeline.publish(result_channel(task.job_id), failure_payload)
        pipeline.eval(
            LOCK_RELEASE_SCRIPT,
            1,
            lock_key(task.xray_image_id, task.ai_model),
            task.job_id,
        )
        pipeline.xack(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            entry_id,
        )
        pipeline.xdel(config.TASK_STREAM_KEY, entry_id)
        pipeline.execute()
        log(
            "task_moved_to_dlq",
            level="error",
            job_id=task.job_id,
            stream_id=entry_id,
            attempt=task.attempt,
        )

    def _reject_invalid(self, entry_id: str, fields: dict, error: Exception) -> None:
        pipeline = self.redis.pipeline(transaction=True)
        pipeline.xadd(
            config.TASK_DLQ_KEY,
            {
                "source_entry_id": entry_id,
                "payload": json.dumps(fields, default=str),
                "error": str(error),
                "failed_at": utc_now_iso(),
            },
        )
        pipeline.xack(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            entry_id,
        )
        pipeline.xdel(config.TASK_STREAM_KEY, entry_id)
        pipeline.execute()
        log(
            "invalid_task_moved_to_dlq",
            level="error",
            stream_id=entry_id,
            error=str(error),
        )

    def _process_entry(self, entry_id: str, fields: dict) -> None:
        try:
            task = PredictionTask.from_mapping(fields)
        except TaskValidationError as error:
            self._reject_invalid(entry_id, fields, error)
            return

        deliveries = self._delivery_count(entry_id)
        effective_attempt = max(task.attempt, deliveries)
        task = task.with_attempt(effective_attempt)
        if effective_attempt > config.MAX_TASK_ATTEMPTS:
            self._retry_or_dlq(
                entry_id,
                task.with_attempt(config.MAX_TASK_ATTEMPTS),
                RuntimeError("최대 처리 횟수를 초과한 Pending 작업"),
            )
            return

        try:
            result = self.handle(task)
            self._complete(entry_id, task, result)
        except Exception as error:  # noqa: BLE001 - Worker 지속 실행
            log(
                "task_failed",
                level="error",
                job_id=task.job_id,
                attempt=task.attempt,
                error=str(error),
            )
            traceback.print_exc()
            self._retry_or_dlq(entry_id, task, error)

    def _claim_stale(self) -> list[tuple[str, dict]]:
        claimed = self.redis.xautoclaim(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            self.consumer_name,
            min_idle_time=config.TASK_CLAIM_IDLE_MS,
            start_id="0-0",
            count=1,
        )
        return list(claimed[1]) if len(claimed) > 1 else []

    def run(self) -> None:
        while True:
            try:
                ensure_task_consumer_group(self.redis)
                break
            except Exception as error:  # noqa: BLE001
                log("group_create_retry", level="warning", error=str(error))
                time.sleep(1)

        log(
            "stream_waiting",
            stream=config.TASK_STREAM_KEY,
            group=config.TASK_CONSUMER_GROUP,
            consumer=self.consumer_name,
        )
        while True:
            try:
                entries = self._claim_stale()
                if not entries:
                    response = self.redis.xreadgroup(
                        config.TASK_CONSUMER_GROUP,
                        self.consumer_name,
                        streams={config.TASK_STREAM_KEY: ">"},
                        count=1,
                        block=5_000,
                    )
                    entries = response[0][1] if response else []
                for entry_id, fields in entries:
                    self._process_entry(entry_id, fields)
            except Exception as error:  # noqa: BLE001
                if "NOGROUP" in str(error):
                    try:
                        ensure_task_consumer_group(self.redis)
                    except redis.RedisError as group_error:
                        log(
                            "group_recreate_failed",
                            level="warning",
                            error=str(group_error),
                        )
                log("stream_read_retry", level="warning", error=str(error))
                time.sleep(1)


def main() -> None:
    PredictionWorker().run()


if __name__ == "__main__":
    main()
