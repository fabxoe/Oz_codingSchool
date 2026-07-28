import asyncio
import unittest

from app.core.redis_client import acquire_lock, lock_key, release_lock


class FakeAsyncRedis:
    """Redis가 없어도 SET NX와 compare-and-delete 경쟁 조건을 검증한다."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.guard = asyncio.Lock()

    async def set(
        self,
        key: str,
        value: str,
        *,
        ex: int,
        nx: bool,
    ) -> bool | None:
        del ex
        async with self.guard:
            if nx and key in self.values:
                return None
            self.values[key] = value
            return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def eval(
        self,
        script: str,
        number_of_keys: int,
        key: str,
        owner: str,
    ) -> int:
        del script, number_of_keys
        async with self.guard:
            if self.values.get(key) != owner:
                return 0
            del self.values[key]
            return 1


class RedisLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_concurrent_requests_have_one_owner(self) -> None:
        client = FakeAsyncRedis()
        owners = [f"job-{index}" for index in range(20)]

        acquired = await asyncio.gather(
            *(
                acquire_lock(client, 41, "pneumonia_ensemble_v1", owner)
                for owner in owners
            )
        )

        self.assertEqual(sum(acquired), 1)
        winning_owner = owners[acquired.index(True)]
        self.assertEqual(
            await client.get(lock_key(41, "pneumonia_ensemble_v1")),
            winning_owner,
        )

    async def test_non_owner_cannot_release_lock(self) -> None:
        client = FakeAsyncRedis()
        self.assertTrue(
            await acquire_lock(
                client,
                41,
                "pneumonia_ensemble_v1",
                "job-owner",
            )
        )

        released = await release_lock(
            client,
            41,
            "pneumonia_ensemble_v1",
            "job-other",
        )

        self.assertFalse(released)
        self.assertEqual(
            await client.get(lock_key(41, "pneumonia_ensemble_v1")),
            "job-owner",
        )

    async def test_owner_can_release_lock(self) -> None:
        client = FakeAsyncRedis()
        await acquire_lock(
            client,
            41,
            "pneumonia_ensemble_v1",
            "job-owner",
        )

        released = await release_lock(
            client,
            41,
            "pneumonia_ensemble_v1",
            "job-owner",
        )

        self.assertTrue(released)
        self.assertIsNone(
            await client.get(lock_key(41, "pneumonia_ensemble_v1"))
        )

    def test_lock_scope_includes_image_and_model(self) -> None:
        first = lock_key(41, "pneumonia_ensemble_v1")
        changed_image = lock_key(42, "pneumonia_ensemble_v1")
        changed_model = lock_key(41, "pneumonia_ensemble_v2")

        self.assertEqual(len({first, changed_image, changed_model}), 3)


if __name__ == "__main__":
    unittest.main()
