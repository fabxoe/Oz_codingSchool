# advanced_redis_impl QA 결과

검증일: 2026-07-28

## 과제 체크리스트

| 체크 항목 | 상태 | 구현·증빙 |
|---|---:|---|
| Redis 컨테이너 | ✅ | Redis 8, healthcheck, AOF, named volume, restart 정책 |
| FastAPI 비동기 Redis Client | ✅ | `redis.asyncio`, 재연결 루프, Result Consumer Group |
| Worker 동기 Redis Client | ✅ | `redis.Redis`, Task Consumer Group |
| Queue → Worker → Pub/Sub | ✅ | Task/Result Streams + 완료 알림 Pub/Sub |
| 동일 이미지·모델 캐시 | ✅ | 실제 `xray_image_id + ai_model` 조회 및 유니크 제약 |
| 중복 요청 방지 | ✅ | `SET NX EX`, job 소유자 비교-삭제 Lua |
| 다중 Worker | ✅ | Consumer Group 단일 전달 통합 테스트 |
| 미완료 작업 복구 | ✅ | Task 60초, Result 30초 `XAUTOCLAIM` |
| 재시도 및 DLQ | ✅ | Task 3회와 1·2·4초, Result 10회, 양쪽 DLQ |
| app/AI 의존성 분리 | ✅ | `app`, `ai`, `dev` group; Worker runtime에 uv 없음 |
| 전체 추론 테스트 | ✅ | Fake Predictor와 실제 609MB 모델 번들 모두 검증 |
| QA 문서와 체크 증빙 | ✅ | 본 문서와 1·2·3단계 설계 문서 |

## 자동 테스트

모델 없는 기본 테스트:

```bash
uv run python -m unittest discover -s tests -v
```

결과: 14개 통과, Redis 통합 테스트 5개는 환경 변수 미설정으로 skip.

실제 Redis 통합 테스트:

```bash
docker compose up -d redis
RUN_REDIS_INTEGRATION=1 uv run python -m unittest \
  tests.test_streams_integration -v
```

결과: 5개 통과.

통합 환경 변수를 켠 전체 실행 결과는 총 19개 테스트 통과다.

- 20개 Stream entry가 두 Consumer에 중복 없이 한 번씩 전달됨
- 죽은 Consumer의 Pending entry를 다른 Consumer가 회수
- Result Stream 기록 성공 뒤에만 Task ACK 및 삭제
- 3회 실패 후 Task DLQ, `failed` 상태, 안전한 락 해제
- Redis 설정이 `appendonly=yes`, `appendfsync=everysec`

동시 요청 테스트에서는 요청 20건의 `job_id`가 하나였고 Task Stream
`XADD`도 정확히 1건이었다. 다른 job 소유자의 락 해제 거부 테스트도 통과했다.

## 빌드·마이그레이션

```bash
uv run alembic upgrade head
uv run alembic current
docker compose config --quiet
docker build -f worker/Dockerfile -t advanced-redis-impl-ai-worker-contract-test .
docker run --rm advanced-redis-impl-ai-worker-contract-test \
  python -c "from shared.task_contract import PredictionTask; import worker.main"
```

결과:

- Alembic `c1a7f30d9e42 (head)`
- Compose 설정 검증 통과
- AI dependency group의 CPU PyTorch Worker 이미지 빌드 통과
- 최종 Worker 이미지 import 통과
- 최종 Worker 이미지에서 `uv` 실행 파일이 없음을 확인

## 장애 복구 검증

AOF flush 전에 Task Stream entry를 Consumer가 읽고 ACK하지 않아 Pending 1건을
만든 뒤 Redis 컨테이너를 재시작했다.

```text
재시작 전: stream length=1, pending=1
재시작 후: stream length=1, pending=1
XAUTOCLAIM: 같은 entry ID를 worker-after-restart가 회수
```

비어 있는 Stream의 Consumer Group이 재시작 중 사라지는 경우도 확인했으며,
`NOGROUP` 발생 시 API와 Worker가 그룹을 자동 재생성하도록 보완했다.

## Result Stream과 DB 멱등성 검증

구독자를 두지 않은 상태에서 같은 `job_id`의 Result entry를 두 번 기록했다.
실행 중인 FastAPI Result Consumer가 두 entry를 처리한 결과:

```text
duplicate_result_rows=1
job_status=done
result_pending=0
lock_released=true
```

검증용 DB 행과 Redis 키는 확인 직후 제거했다. 이는 Pub/Sub 메시지 유실과
Result 중복 전달이 있어도 DB 결과가 한 행이라는 것을 확인한다.

## 실제 모델·다중 Worker 검증

609MB `pneumonia_ensemble_v1` 번들의 체크포인트 10개, manifest,
rank reference 파일을 확인한 뒤 Worker 두 개를 실행했다.

```bash
docker compose up -d --scale ai-worker=2 ai-worker
```

두 Worker 모두 약 18초에 모델 로딩을 완료하고 `pneumonia-workers` Consumer
Group에서 대기했다. 실제 DB의 X-ray로 전체 경로를 실행한 결과:

```text
첫 요청:       202 queued (3.115초)
Worker 대기:   0.031초
실제 추론:     3.504초
전체 Worker:   3.536초
Result 저장:   done, result_id=3
예측 결과:     is_pneumonia=true, confidence=0.7372
동일 재요청:   200 cached=true (0.005초)
```

작업은 Worker 2가 한 번만 처리했고, Result Consumer가 DB 저장과 Result Stream
ACK, 안전한 락 해제를 완료했다. Worker 1은 같은 작업을 중복 처리하지 않았다.

모델이 없는 CI에서는 Fake Predictor 테스트가 같은 Stream 전체 경로를 검증한다.
