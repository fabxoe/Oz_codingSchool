"""폐렴 예측 Worker.

Redis 큐에서 작업을 하나씩 꺼내 모델 추론을 수행하고,
결과를 DB에 직접 저장하지 않고 Redis Pub/Sub 채널로 publish한다.
FastAPI가 그 채널을 구독하고 있다가 받은 결과를 DB에 저장한다.

이 프로세스가 모델을 독점하므로 동시 요청으로 인한 내부 상태 꼬임이 없다.
처리량을 늘리려면 프로세스를 늘린다: docker compose up --scale ai-worker=2

다중 워커 안전성:
  BLPOP은 Redis가 보장하는 원자적 연산이라, 여러 워커가 동시에 같은 큐를
  바라보고 있어도 같은 작업을 두 워커가 동시에 꺼내가는 일은 없다.
  (Redis 공식 문서 기준 — 하나의 클라이언트만 팝에 성공한다)
"""

from __future__ import annotations

import json
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from worker import config
from worker.model import PneumoniaEnsemble
from worker.redis_client import (
    create_redis_client,
    job_key,
    release_lock,
    result_channel,
)
from shared.task_contract import PredictionTask, TaskValidationError


def log(event: str, *, level: str = "info", **fields: Any) -> None:
    """검색 가능한 한 줄 JSON 로그를 stdout에 기록한다."""
    print(
        json.dumps(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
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
    """DB에 저장된 URL을 실제 파일 경로로 바꾼다.

    "/media/xray/abc.png"  ->  MEDIA_ROOT/xray/abc.png
    """
    relative = image_url.removeprefix("/media/").lstrip("/")
    return Path(config.MEDIA_ROOT) / relative


class PredictionWorker:

    def __init__(self) -> None:
        log("redis_connecting")
        self.redis = create_redis_client()

        log("model_loading", model=config.AI_MODEL_NAME)
        started = time.perf_counter()
        self.predictor = PneumoniaEnsemble()
        self.handlers: dict[str, Callable[[PredictionTask], dict[str, object]]] = {
            "predict_pneumonia": self.predict_pneumonia,
        }
        log(
            "model_loaded",
            model=config.AI_MODEL_NAME,
            elapsed_seconds=round(time.perf_counter() - started, 3),
        )

    # ------------------------------------------------------------
    # 작업 상태 관리 (참고용 상태 기록. 실제 응답은 Pub/Sub으로 전달된다)
    # ------------------------------------------------------------

    def _update_job(self, job_id: str, **fields) -> None:
        key = job_key(job_id)
        self.redis.hset(key, mapping={k: str(v) for k, v in fields.items()})
        self.redis.expire(key, config.JOB_TTL_SECONDS)

    def _publish_result(self, job_id: str, payload: dict) -> None:
        """FastAPI가 subscribe 중인 채널로 결과를 publish한다.

        FastAPI가 이 순간 구독 중이 아니면(예: 이미 타임아웃으로 포기한 경우)
        메시지는 유실된다 — Redis Pub/Sub은 구독자가 없으면 메시지를 보관하지
        않는다. 이는 이번 아키텍처 단계에서 감수하기로 한 트레이드오프다.
        """
        self.redis.publish(result_channel(job_id), json.dumps(payload))

    def _release_lock(
        self,
        xray_image_id: int,
        ai_model: str,
        job_id: str,
    ) -> None:
        """다른 작업이 새로 획득한 락은 삭제하지 않는다."""
        release_lock(
            self.redis,
            xray_image_id,
            ai_model,
            job_id,
        )

    # ------------------------------------------------------------
    # 작업 Handler
    # ------------------------------------------------------------

    def predict_pneumonia(self, task: PredictionTask) -> dict[str, object]:
        """메시지에 고정된 이미지로 동기 추론한다."""
        if task.ai_model != config.AI_MODEL_NAME:
            raise ValueError(f"지원하지 않는 AI 모델입니다: {task.ai_model}")

        image_path = resolve_image_path(task.image_url)
        if not image_path.exists():
            raise FileNotFoundError(f"이미지 파일을 찾을 수 없습니다: {image_path}")
        return self.predictor.predict(image_path)

    def handle(self, task: PredictionTask) -> None:
        job_id = task.job_id
        record_id = task.record_id
        xray_image_id = task.xray_image_id
        ai_model = task.ai_model
        queued_at = datetime.fromisoformat(task.created_at)
        if queued_at.tzinfo is None:
            queued_at = queued_at.replace(tzinfo=timezone.utc)
        queue_wait_seconds = max(
            0.0,
            (datetime.now(timezone.utc) - queued_at).total_seconds(),
        )

        log(
            "task_started",
            job_id=job_id,
            task_name=task.task_name,
            record_id=record_id,
            xray_image_id=xray_image_id,
            ai_model=ai_model,
            attempt=task.attempt,
            queue_wait_seconds=round(queue_wait_seconds, 3),
        )
        self._update_job(job_id, status="processing")

        handler = self.handlers.get(task.task_name)
        if handler is None:
            raise ValueError(f"등록되지 않은 작업입니다: {task.task_name}")
        started = time.perf_counter()
        result = handler(task)
        inference_seconds = time.perf_counter() - started
        total_seconds = queue_wait_seconds + inference_seconds
        log(
            "inference_completed",
            job_id=job_id,
            is_pneumonia=result["is_pneumonia"],
            confidence=round(float(result["confidence"]), 4),
            inference_seconds=round(inference_seconds, 3),
            total_seconds=round(total_seconds, 3),
        )

        # 3. Pub/Sub은 구독 전 메시지를 보관하지 않으므로, 결과를 Hash에 먼저
        #    기록한 뒤 publish한다. 늦게 구독한 FastAPI는 Hash에서 복구한다.
        payload = {
            "status": "done",
            "job_id": job_id,
            "record_id": record_id,
            "xray_image_id": xray_image_id,
            "ai_model": ai_model,
            "attempt": task.attempt,
            "is_pneumonia": result["is_pneumonia"],
            "confidence": result["confidence"],
            "queue_wait_seconds": round(queue_wait_seconds, 6),
            "inference_seconds": round(inference_seconds, 6),
            "total_seconds": round(total_seconds, 6),
        }
        self._update_job(
            job_id,
            status="done",
            result_payload=json.dumps(payload),
        )

        # 4. FastAPI가 subscribe 중인 채널로 결과를 전달한다.
        self._publish_result(job_id, payload)
        self._release_lock(xray_image_id, ai_model, job_id)
        log("task_completed", job_id=job_id)

    def run(self) -> None:
        log("queue_waiting", queue=config.QUEUE_KEY)
        while True:
            # BLPOP: 큐가 빌 때까지 블로킹. timeout=5 로 주기적으로 깨어난다.
            # 여러 워커가 동시에 BLPOP을 걸어도, Redis가 원자적으로 처리하므로
            # 하나의 작업은 정확히 한 워커에게만 전달된다.
            try:
                popped = self.redis.blpop(config.QUEUE_KEY, timeout=5)
            except Exception as error:  # noqa: BLE001 - 연결 문제로 죽으면 안 된다
                log("queue_read_retry", level="warning", error=str(error))
                time.sleep(1)
                continue
            if popped is None:
                continue

            _, raw = popped
            try:
                task = PredictionTask.from_json(raw)
            except TaskValidationError as error:
                log(
                    "invalid_task_rejected",
                    level="error",
                    error=str(error),
                    raw=raw,
                )
                continue

            try:
                self.handle(task)
            except Exception as error:  # noqa: BLE001 - Worker는 죽으면 안 된다
                log(
                    "task_failed",
                    level="error",
                    job_id=task.job_id,
                    error=str(error),
                )
                traceback.print_exc()
                job_id = task.job_id
                record_id = task.record_id
                xray_image_id = task.xray_image_id
                ai_model = task.ai_model
                payload = {
                    "status": "failed",
                    "job_id": job_id,
                    "record_id": record_id,
                    "xray_image_id": xray_image_id,
                    "ai_model": ai_model,
                    "attempt": task.attempt,
                    "error": str(error),
                }
                self._update_job(
                    job_id,
                    status="failed",
                    error=str(error),
                    result_payload=json.dumps(payload),
                )
                self._publish_result(job_id, payload)
                if xray_image_id:
                    self._release_lock(xray_image_id, ai_model, job_id)


def main() -> None:
    worker = PredictionWorker()
    worker.run()


if __name__ == "__main__":
    main()
