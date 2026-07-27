"""Worker용 Redis 연결 관리.

동기 방식으로 Redis 큐에서 작업을 가져오고 상태를 업데이트하는 데 사용한다.
"""

import redis

from worker.config import (
    JOB_KEY_PREFIX,
    LOCK_KEY_PREFIX,
    QUEUE_KEY,
    REDIS_HOST,
    REDIS_PORT,
)

# 커넥션 풀을 활용하는 동기 Redis 클라이언트
redis_client = redis.Redis(
    host=REDIS_HOST,
    port=REDIS_PORT,
    decode_responses=True,
)


def get_redis() -> redis.Redis:
    """Redis 클라이언트 반환."""
    return redis_client


def job_key(job_id: str) -> str:
    return f"{JOB_KEY_PREFIX}{job_id}"


def lock_key(record_id: int) -> str:
    return f"{LOCK_KEY_PREFIX}{record_id}"