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
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text

from worker import config
from worker.model import PneumoniaEnsemble
from worker.redis_client import create_redis_client, job_key, lock_key, result_channel


def log(message: str) -> None:
    """컨테이너 로그에 바로 보이도록 시각을 붙여 출력한다."""
    print(f"[worker {datetime.now():%H:%M:%S}] {message}", flush=True)


def resolve_image_path(image_url: str) -> Path:
    """DB에 저장된 URL을 실제 파일 경로로 바꾼다.

    "/media/xray/abc.png"  ->  MEDIA_ROOT/xray/abc.png
    """
    relative = image_url.removeprefix("/media/").lstrip("/")
    return Path(config.MEDIA_ROOT) / relative


class PredictionWorker:

    def __init__(self) -> None:
        log("Redis 연결 중...")
        self.redis = create_redis_client()

        log("DB 연결 중...")
        # pool_pre_ping: 오래 대기하다 끊긴 커넥션을 자동으로 되살린다.
        # Worker는 이제 조회(이미지 경로 확인)에만 DB를 쓰고, 결과 저장은 하지 않는다.
        self.engine = create_engine(config.DATABASE_URL, pool_pre_ping=True)

        log("모델 로딩 중... (약 609MB, 시간이 걸립니다)")
        started = time.time()
        self.predictor = PneumoniaEnsemble()
        log(f"모델 로딩 완료 ({time.time() - started:.1f}초)")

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

    def _release_lock(self, record_id: int) -> None:
        self.redis.delete(lock_key(record_id))

    # ------------------------------------------------------------
    # DB (조회 전용 — 결과 저장은 더 이상 Worker의 책임이 아니다)
    # ------------------------------------------------------------

    def _fetch_image_url(self, record_id: int) -> str | None:
        """진료기록에 연결된 X-ray 이미지 URL을 가져온다."""
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT image_url FROM xray_images "
                    "WHERE record_id = :record_id "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"record_id": record_id},
            ).first()
        return row[0] if row else None

    # ------------------------------------------------------------
    # 작업 처리
    # ------------------------------------------------------------

    def handle(self, task: dict) -> None:
        job_id = task["job_id"]
        record_id = int(task["record_id"])

        log(f"작업 시작 job={job_id} record={record_id}")
        self._update_job(job_id, status="processing")

        # 1. 이미지 경로 확인
        image_url = self._fetch_image_url(record_id)
        if image_url is None:
            raise FileNotFoundError("진료기록에 연결된 X-ray 이미지가 없습니다.")

        image_path = resolve_image_path(image_url)
        if not image_path.exists():
            raise FileNotFoundError(f"이미지 파일을 찾을 수 없습니다: {image_path}")

        # 2. 추론
        started = time.time()
        result = self.predictor.predict(image_path)
        elapsed = time.time() - started
        log(
            f"추론 완료 ({elapsed:.2f}초) "
            f"폐렴={result['is_pneumonia']} confidence={result['confidence']:.4f}"
        )

        # 3. Pub/Sub은 구독 전 메시지를 보관하지 않으므로, 결과를 Hash에 먼저
        #    기록한 뒤 publish한다. 늦게 구독한 FastAPI는 Hash에서 복구한다.
        payload = {
            "status": "done",
            "is_pneumonia": result["is_pneumonia"],
            "confidence": result["confidence"],
        }
        self._update_job(
            job_id,
            status="done",
            result_payload=json.dumps(payload),
        )

        # 4. FastAPI가 subscribe 중인 채널로 결과를 전달한다.
        self._publish_result(job_id, payload)
        self._release_lock(record_id)
        log(f"작업 완료 job={job_id}")

    def run(self) -> None:
        log(f"큐 대기 시작: {config.QUEUE_KEY}")
        while True:
            # BLPOP: 큐가 빌 때까지 블로킹. timeout=5 로 주기적으로 깨어난다.
            # 여러 워커가 동시에 BLPOP을 걸어도, Redis가 원자적으로 처리하므로
            # 하나의 작업은 정확히 한 워커에게만 전달된다.
            try:
                popped = self.redis.blpop(config.QUEUE_KEY, timeout=5)
            except Exception as error:  # noqa: BLE001 - 연결 문제로 죽으면 안 된다
                log(f"큐 대기 재시도: {error}")
                time.sleep(1)
                continue
            if popped is None:
                continue

            _, raw = popped
            try:
                task = json.loads(raw)
            except json.JSONDecodeError:
                log(f"잘못된 작업 형식 무시: {raw!r}")
                continue

            try:
                self.handle(task)
            except Exception as error:  # noqa: BLE001 - Worker는 죽으면 안 된다
                log(f"작업 실패: {error}")
                traceback.print_exc()
                payload = {"status": "failed", "error": str(error)}
                self._update_job(
                    task["job_id"],
                    status="failed",
                    error=str(error),
                    result_payload=json.dumps(payload),
                )
                self._publish_result(task["job_id"], payload)
                self._release_lock(int(task["record_id"]))


def main() -> None:
    worker = PredictionWorker()
    worker.run()


if __name__ == "__main__":
    main()
