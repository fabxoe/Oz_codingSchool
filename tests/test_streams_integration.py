import os
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import redis

from shared.task_contract import PredictionTask
from worker import config
from worker.main import PredictionWorker
from worker.redis_client import ensure_task_consumer_group


class FailingPredictor:
    def predict(self, source):
        del source
        raise RuntimeError("expected inference failure")


class SuccessfulPredictor:
    def predict(self, source):
        del source
        return {"is_pneumonia": True, "confidence": 0.9123}


@unittest.skipUnless(
    os.getenv("RUN_REDIS_INTEGRATION") == "1",
    "RUN_REDIS_INTEGRATION=1일 때 Redis 통합 테스트 실행",
)
class RedisStreamsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.redis = redis.Redis(
            host=os.getenv("REDIS_HOST", "localhost"),
            port=int(os.getenv("REDIS_PORT", "6379")),
            db=15,
            decode_responses=True,
        )
        cls.redis.ping()

    def setUp(self) -> None:
        self.redis.flushdb()

    def test_one_entry_is_delivered_to_only_one_worker(self) -> None:
        stream = f"test:tasks:{uuid.uuid4().hex}"
        group = "workers"
        self.redis.xgroup_create(stream, group, id="0-0", mkstream=True)
        expected_ids = {
            self.redis.xadd(stream, {"job_id": str(index)})
            for index in range(20)
        }

        received: dict[str, str] = {}
        for index in range(20):
            consumer = f"worker-{index % 2}"
            response = self.redis.xreadgroup(
                group,
                consumer,
                streams={stream: ">"},
                count=1,
            )
            entry_id, _ = response[0][1][0]
            self.assertNotIn(entry_id, received)
            received[entry_id] = consumer

        self.assertEqual(set(received), expected_ids)
        self.assertEqual(set(received.values()), {"worker-0", "worker-1"})

    def test_stale_pending_entry_is_claimed_by_another_worker(self) -> None:
        stream = f"test:tasks:{uuid.uuid4().hex}"
        group = "workers"
        self.redis.xgroup_create(stream, group, id="0-0", mkstream=True)
        entry_id = self.redis.xadd(stream, {"job_id": "job-1"})
        self.redis.xreadgroup(
            group,
            "worker-dead",
            streams={stream: ">"},
            count=1,
        )

        claimed = self.redis.xautoclaim(
            stream,
            group,
            "worker-alive",
            min_idle_time=0,
            start_id="0-0",
            count=1,
        )

        self.assertEqual(claimed[1][0][0], entry_id)
        pending = self.redis.xpending_range(
            stream,
            group,
            min=entry_id,
            max=entry_id,
            count=1,
        )
        self.assertEqual(pending[0]["consumer"], "worker-alive")

    def test_three_failures_move_task_to_dlq(self) -> None:
        # Worker의 고정 키를 쓰는 테스트이므로 격리된 Redis DB 15를 사용한다.
        worker = PredictionWorker(
            redis_client=self.redis,
            predictor=FailingPredictor(),
        )
        ensure_task_consumer_group(self.redis)
        task = PredictionTask.create(
            job_id="b" * 32,
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/missing.png",
            ai_model=config.AI_MODEL_NAME,
        )
        self.redis.set(
            f"{config.LOCK_KEY_PREFIX}19:{config.AI_MODEL_NAME}",
            task.job_id,
        )
        self.redis.xadd(config.TASK_STREAM_KEY, task.to_stream_fields())

        with patch("worker.main.time.sleep", return_value=None):
            for _ in range(3):
                response = self.redis.xreadgroup(
                    config.TASK_CONSUMER_GROUP,
                    worker.consumer_name,
                    streams={config.TASK_STREAM_KEY: ">"},
                    count=1,
                )
                entry_id, fields = response[0][1][0]
                worker._process_entry(entry_id, fields)

        self.assertEqual(self.redis.xlen(config.TASK_DLQ_KEY), 1)
        job = self.redis.hgetall(f"{config.JOB_KEY_PREFIX}{task.job_id}")
        self.assertEqual(job["status"], "failed")
        self.assertIsNone(
            self.redis.get(
                f"{config.LOCK_KEY_PREFIX}19:{config.AI_MODEL_NAME}"
            )
        )

    def test_task_is_acked_only_after_result_stream_write(self) -> None:
        worker = PredictionWorker(
            redis_client=self.redis,
            predictor=SuccessfulPredictor(),
        )
        ensure_task_consumer_group(self.redis)
        task = PredictionTask.create(
            job_id="c" * 32,
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/fake.png",
            ai_model=config.AI_MODEL_NAME,
        )
        entry_id = self.redis.xadd(
            config.TASK_STREAM_KEY,
            task.to_stream_fields(),
        )
        response = self.redis.xreadgroup(
            config.TASK_CONSUMER_GROUP,
            worker.consumer_name,
            streams={config.TASK_STREAM_KEY: ">"},
            count=1,
        )

        with patch(
            "worker.main.resolve_image_path",
            return_value=Path(__file__),
        ):
            worker._process_entry(*response[0][1][0])

        self.assertEqual(self.redis.xlen(config.RESULT_STREAM_KEY), 1)
        self.assertEqual(self.redis.xlen(config.TASK_STREAM_KEY), 0)
        self.assertEqual(
            self.redis.xpending(
                config.TASK_STREAM_KEY,
                config.TASK_CONSUMER_GROUP,
            )["pending"],
            0,
        )
        self.assertEqual(
            self.redis.hget(
                f"{config.JOB_KEY_PREFIX}{task.job_id}",
                "status",
            ),
            "inference_done",
        )
        self.assertNotEqual(entry_id, "")

    def test_redis_is_configured_for_aof_everysec(self) -> None:
        self.assertEqual(self.redis.config_get("appendonly")["appendonly"], "yes")
        self.assertEqual(
            self.redis.config_get("appendfsync")["appendfsync"],
            "everysec",
        )
