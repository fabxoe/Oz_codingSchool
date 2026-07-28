"""Worker 설정.

API 서버(app/core/config.py)와 별도로 둔다.
Worker 컨테이너에는 FastAPI 코드가 없으므로 pydantic-settings 대신
표준 라이브러리만 사용해 의존성을 최소화한다.
"""

import os

# --- Redis ---
REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

TASK_STREAM_KEY = "pneumonia:tasks"
RESULT_STREAM_KEY = "pneumonia:results"
TASK_DLQ_KEY = "pneumonia:tasks:dlq"
TASK_CONSUMER_GROUP = "pneumonia-workers"
JOB_KEY_PREFIX = "pneumonia:job:"
LOCK_KEY_PREFIX = "pneumonia:lock:"
RESULT_CHANNEL_PREFIX = "pneumonia:result:"

JOB_TTL_SECONDS = 60 * 60  # 1시간
TASK_CLAIM_IDLE_MS = 60_000
MAX_TASK_ATTEMPTS = 3
TASK_BACKOFF_SECONDS = (1, 2, 4)

# --- 파일 ---
# 업로드된 X-ray 이미지가 저장된 위치.
# DB에는 "/media/xray/<uuid>.png" 형태의 URL이 저장되어 있고,
# 실제 파일은 MEDIA_ROOT 아래에 있다.
MEDIA_ROOT = os.getenv("MEDIA_ROOT", "/app/media")

# --- 모델 ---
AI_MODEL_NAME = "pneumonia_ensemble_v1"
