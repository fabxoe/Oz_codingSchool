"""Redis 연결 관리.

폐렴 예측 작업 큐(Queue), 작업 상태, 결과 Pub/Sub 채널에 사용한다.
FastAPI는 비동기 서버이므로 redis.asyncio 클라이언트를 쓴다.
"""

import redis.asyncio as redis

from app.core.config import settings

# Stream/작업 상태/채널 키 규칙 (worker/config.py 와 반드시 일치해야 한다)
TASK_STREAM_KEY = "pneumonia:tasks"
RESULT_STREAM_KEY = "pneumonia:results"
TASK_DLQ_KEY = "pneumonia:tasks:dlq"
RESULT_DLQ_KEY = "pneumonia:results:dlq"
TASK_CONSUMER_GROUP = "pneumonia-workers"
RESULT_CONSUMER_GROUP = "pneumonia-api"
JOB_KEY_PREFIX = "pneumonia:job:"
LOCK_KEY_PREFIX = "pneumonia:lock:"
RESULT_CHANNEL_PREFIX = "pneumonia:result:"
JOB_TTL_SECONDS = 60 * 60  # 1시간
LOCK_TTL_SECONDS = 60 * 10  # 10분
TASK_CLAIM_IDLE_MS = 60_000
RESULT_CLAIM_IDLE_MS = 30_000
MAX_TASK_ATTEMPTS = 3
MAX_RESULT_ATTEMPTS = 10

# 커넥션 풀은 클라이언트 내부에서 관리되므로 모듈 단위로 하나만 만든다.
redis_client = redis.Redis(
    host=settings.REDIS_HOST,
    port=settings.REDIS_PORT,
    decode_responses=True,
)


async def get_redis() -> redis.Redis:
    """FastAPI 의존성으로 주입할 Redis 클라이언트."""
    return redis_client


async def ensure_consumer_group(
    client: redis.Redis,
    stream: str,
    group: str,
) -> None:
    """기존 backlog도 읽도록 0-0에서 Consumer Group을 만든다."""
    try:
        await client.xgroup_create(stream, group, id="0-0", mkstream=True)
    except redis.ResponseError as error:
        if "BUSYGROUP" not in str(error):
            raise


def job_key(job_id: str) -> str:
    return f"{JOB_KEY_PREFIX}{job_id}"


def lock_key(xray_image_id: int, ai_model: str) -> str:
    return f"{LOCK_KEY_PREFIX}{xray_image_id}:{ai_model}"


async def acquire_lock(
    client: redis.Redis,
    xray_image_id: int,
    ai_model: str,
    job_id: str,
) -> bool:
    return bool(
        await client.set(
            lock_key(xray_image_id, ai_model),
            job_id,
            ex=LOCK_TTL_SECONDS,
            nx=True,
        )
    )


async def release_lock(
    client: redis.Redis,
    xray_image_id: int,
    ai_model: str,
    job_id: str,
) -> bool:
    script = """
    if redis.call('GET', KEYS[1]) == ARGV[1] then
        return redis.call('DEL', KEYS[1])
    end
    return 0
    """
    return bool(
        await client.eval(
            script, 1, lock_key(xray_image_id, ai_model), job_id
        )
    )


def result_channel(job_id: str) -> str:
    """Worker가 예측 결과를 publish하는 채널.

    FastAPI는 이 채널을 subscribe해서 결과가 오는 순간 응답한다.
    """
    return f"{RESULT_CHANNEL_PREFIX}{job_id}"
