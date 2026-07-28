import asyncio
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.repositories.prediction_repository import PredictionRepository
from app.services import prediction_service
from app.services.prediction_service import PredictionService


class FakePubSub:
    async def subscribe(self, channel: str) -> None:
        self.channel = channel

    async def get_message(self, **kwargs):
        del kwargs
        await asyncio.sleep(0)

    async def unsubscribe(self, channel: str) -> None:
        del channel

    async def aclose(self) -> None:
        return None


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.stream_entries: list[dict[str, str]] = []
        self.guard = asyncio.Lock()

    async def set(self, key, value, *, ex, nx):
        del ex
        async with self.guard:
            if nx and key in self.values:
                return None
            self.values[key] = value
            return True

    async def get(self, key):
        return self.values.get(key)

    async def hset(self, key, *, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def expire(self, key, seconds):
        del key, seconds
        return True

    def pubsub(self):
        return FakePubSub()

    async def xadd(self, stream, fields):
        del stream
        self.stream_entries.append(dict(fields))
        return f"{len(self.stream_entries)}-0"

    async def eval(self, script, number_of_keys, key, owner):
        del script, number_of_keys
        async with self.guard:
            if self.values.get(key) != owner:
                return 0
            del self.values[key]
            return 1


class FakeDb:
    async def rollback(self) -> None:
        return None


class PredictionServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_requests_create_exactly_one_stream_entry(self) -> None:
        client = FakeRedis()
        xray = SimpleNamespace(id=41, image_url="/media/xray/test.png")

        with (
            patch.object(
                PredictionRepository,
                "get_medical_record",
                new=AsyncMock(return_value=object()),
            ),
            patch.object(
                PredictionRepository,
                "get_latest_xray",
                new=AsyncMock(return_value=xray),
            ),
            patch.object(
                PredictionRepository,
                "get_cached_result",
                new=AsyncMock(return_value=None),
            ),
            patch.object(
                prediction_service,
                "FAST_RESULT_TIMEOUT_SECONDS",
                0.005,
            ),
        ):
            responses = await asyncio.gather(
                *(
                    PredictionService.request_prediction(
                        FakeDb(),
                        client,
                        record_id=7,
                    )
                    for _ in range(20)
                )
            )

        self.assertEqual(len(client.stream_entries), 1)
        self.assertEqual({code for _, code in responses}, {202})
        self.assertEqual(
            len({body["job_id"] for body, _ in responses}),
            1,
        )

    async def test_db_cache_is_available_when_redis_is_down(self) -> None:
        cached = SimpleNamespace(
            id=3,
            job_id="a" * 32,
            record_id=7,
            is_pneumonia=False,
            confidence=0.9,
            heatmap_url=None,
            ai_model="pneumonia_ensemble_v1",
            created_at=datetime.now(UTC),
        )
        xray = SimpleNamespace(id=41, image_url="/media/xray/test.png")

        with (
            patch.object(
                PredictionRepository,
                "get_medical_record",
                new=AsyncMock(return_value=object()),
            ),
            patch.object(
                PredictionRepository,
                "get_latest_xray",
                new=AsyncMock(return_value=xray),
            ),
            patch.object(
                PredictionRepository,
                "get_cached_result",
                new=AsyncMock(return_value=cached),
            ),
        ):
            body, code = await PredictionService.request_prediction(
                FakeDb(),
                object(),
                record_id=7,
            )

        self.assertEqual(code, 200)
        self.assertTrue(body["cached"])
