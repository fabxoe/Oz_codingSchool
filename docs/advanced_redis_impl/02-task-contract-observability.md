# advanced_redis_impl 2단계: 작업 계약, 관측성, 의존성 분리

기준 변경 단위: `advanced_redis_impl/redis-lock-idempotency`

참고자료:
[Distributed Task Queue with Python, asyncio and Redis](https://dzone.com/articles/distributed-task-queue-python-asyncio-redis)

## 자료에서 반영한 원칙

분산 작업은 함수 호출 자체가 아니라 직렬화된 메시지 계약으로 취급했다. 모든
작업에 식별자와 생성 시각, 재시도 횟수를 포함하고 Worker가 명시적인 handler
registry를 통해 지원 작업만 실행하도록 제한했다. 로그는 작업 ID로 API와
Worker의 처리 과정을 연결할 수 있어야 한다.

자료의 asyncio 병렬 처리 예시는 네트워크 I/O 중심 작업에 적합하다. 이
프로젝트의 추론은 CPU·메모리 중심이고 하나의 모델 번들이 약 609MB이므로,
한 프로세스에서 동시에 여러 추론을 실행하지 않는다. 처리량은
`docker compose up --scale ai-worker=2`와 같은 프로세스 수평 확장으로 늘린다.

## 메시지 계약

`shared/task_contract.py`를 FastAPI와 Worker가 함께 import한다.

```json
{
  "schema_version": "1",
  "job_id": "32-character-id",
  "task_name": "predict_pneumonia",
  "record_id": 7,
  "xray_image_id": 19,
  "image_url": "/media/xray/example.png",
  "ai_model": "pneumonia_ensemble_v1",
  "created_at": "2026-07-28T00:00:00+00:00",
  "attempt": 1
}
```

필수 필드, 버전, 작업 이름, 양수 ID, ISO 8601 생성 시각을 Worker 진입 전에
검증한다. Worker는 메시지의 `image_url`을 사용하므로 MySQL 연결과 작업 처리
시점의 최신 이미지 재조회가 없어졌다.

## 구조화 로그와 시간

Worker 로그는 한 줄 JSON이며 `job_id`, `record_id`, `xray_image_id`,
`ai_model`, `attempt`를 포함한다. 다음 시간을 각각 기록한다.

- `queue_wait_seconds`: 메시지 생성부터 Worker 처리 시작까지
- `inference_seconds`: 모델 handler 실행 시간
- `total_seconds`: 대기와 추론을 합한 전체 시간

## 의존성 및 이미지

`pyproject.toml`의 dependency group을 다음처럼 분리했다.

- `app`: FastAPI, SQLAlchemy, Alembic, 비동기 MySQL
- `ai`: PyTorch CPU wheel, torchvision, NumPy, Pillow, Redis
- `dev`: 테스트 도구

Worker 이미지는 builder 단계에서 uv로 `ai` 환경만 만들며 최종 이미지에는
가상환경과 코드만 복사한다. 중복 관리되던 `worker/requirements.txt`와 Worker의
SQLAlchemy·PyMySQL 의존성은 제거했다.

## 독립 검증

```bash
uv run python -m unittest tests.test_task_contract -v
docker compose config --quiet
docker build -f worker/Dockerfile .
```

모델 파일은 이미지에 넣지 않으며 실행 환경에서 볼륨으로 제공한다.
