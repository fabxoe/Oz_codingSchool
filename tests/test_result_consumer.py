import unittest
from unittest.mock import AsyncMock

from app.services.result_consumer import PredictionResultConsumer
from shared.task_contract import PredictionResultMessage, PredictionTask


def result_fields() -> dict[str, str]:
    task = PredictionTask.create(
        job_id="d" * 32,
        record_id=7,
        xray_image_id=19,
        image_url="/media/xray/test.png",
        ai_model="pneumonia_ensemble_v1",
    )
    return PredictionResultMessage.create(
        task=task,
        is_pneumonia=False,
        confidence=0.81,
        queue_wait_seconds=0.1,
        inference_seconds=0.2,
        total_seconds=0.3,
    ).to_stream_fields()


class ResultConsumerRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_ninth_failure_stays_pending(self) -> None:
        consumer = PredictionResultConsumer(object())
        consumer._complete = AsyncMock(side_effect=RuntimeError("db down"))
        consumer._delivery_count = AsyncMock(return_value=9)
        consumer._move_to_dlq = AsyncMock()

        await consumer._process_entry("1-0", result_fields())

        consumer._move_to_dlq.assert_not_awaited()

    async def test_tenth_failure_moves_result_to_dlq(self) -> None:
        consumer = PredictionResultConsumer(object())
        consumer._complete = AsyncMock(side_effect=RuntimeError("db down"))
        consumer._delivery_count = AsyncMock(return_value=10)
        consumer._move_to_dlq = AsyncMock()

        await consumer._process_entry("1-0", result_fields())

        consumer._move_to_dlq.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
