"""Worker용 Redis 연결 관리 (동기 클라이언트).

Worker는 asyncio 이벤트 루프 없이 순차적으로 큐를 처리하므로
동기 redis 클라이언트(redis-py)를 그대로 쓴다.

키/채널 규칙은 app/core/redis_client.py 와 반드시 일치해야 한다.
"""

from __future__ import annotations

import redis

from worker import config

LOCK_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def create_redis_client() -> redis.Redis:
    return redis.Redis(
        host=config.REDIS_HOST,
        port=config.REDIS_PORT,
        decode_responses=True,
        # 유휴 상태에서 연결이 끊기지 않도록 keepalive 와 주기적 health check 를 켠다.
        socket_keepalive=True,
        health_check_interval=30,
    )


def job_key(job_id: str) -> str:
    return f"{config.JOB_KEY_PREFIX}{job_id}"


def ensure_task_consumer_group(client: redis.Redis) -> None:
    try:
        client.xgroup_create(
            config.TASK_STREAM_KEY,
            config.TASK_CONSUMER_GROUP,
            id="0-0",
            mkstream=True,
        )
    except redis.ResponseError as error:
        if "BUSYGROUP" not in str(error):
            raise


def lock_key(xray_image_id: int, ai_model: str) -> str:
    return f"{config.LOCK_KEY_PREFIX}{xray_image_id}:{ai_model}"


def release_lock(
    client: redis.Redis,
    xray_image_id: int,
    ai_model: str,
    job_id: str,
) -> bool:
    return bool(
        client.eval(
            LOCK_RELEASE_SCRIPT,
            1,
            lock_key(xray_image_id, ai_model),
            job_id,
        )
    )


def result_channel(job_id: str) -> str:
    """FastAPI가 이 채널을 구독한다. Worker는 추론이 끝나면 여기로 publish한다."""
    return f"{config.RESULT_CHANNEL_PREFIX}{job_id}"
