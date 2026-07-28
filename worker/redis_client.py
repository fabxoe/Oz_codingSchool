"""Worker용 Redis 연결 관리.

FastAPI(app/core/redis_client.py)는 비동기 서버라 redis.asyncio 를 쓰지만,
Worker는 단일 루프에서 큐를 블로킹으로 소비하므로 동기 클라이언트를 쓴다.

큐/작업상태/락 키 규칙은 worker/config.py 에 정의되어 있고,
app/core/redis_client.py 와 반드시 일치해야 한다.
"""

import redis

from worker.config import (
    JOB_KEY_PREFIX,
    LOCK_KEY_PREFIX,
    QUEUE_KEY,
    REDIS_HOST,
    REDIS_PORT,
)

# 커넥션 풀은 클라이언트 내부에서 관리되므로 모듈 단위로 하나만 만든다.
# keepalive / health check 로 유휴 상태에서 연결이 끊기는 것을 막는다.
redis_client = redis.Redis(
    host=REDIS_HOST,
    port=REDIS_PORT,
    decode_responses=True,
    socket_keepalive=True,
    health_check_interval=30,
)


def get_redis() -> redis.Redis:
    """Worker에서 사용할 Redis 클라이언트를 반환한다."""
    return redis_client


def job_key(job_id: str) -> str:
    """작업 상태(Hash)를 저장할 키."""
    return f"{JOB_KEY_PREFIX}{job_id}"


def lock_key(record_id: int) -> str:
    """진료기록 단위 중복 추론 방지 락 키."""
    return f"{LOCK_KEY_PREFIX}{record_id}"


__all__ = [
    "QUEUE_KEY",
    "get_redis",
    "job_key",
    "lock_key",
    "redis_client",
]
