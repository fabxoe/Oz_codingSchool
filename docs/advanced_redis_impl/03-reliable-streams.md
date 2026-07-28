# advanced_redis_impl 3단계: Redis Streams 신뢰성 보완

기준 변경 단위: `advanced_redis_impl/task-contract-observability`

참고자료:

- [Reliable Queue 정리](https://velog.io/@leo4study/Reliable-Queue-%EC%A0%95%EB%A6%AC-with-Redis)
- [Redis Streams 공식 문서](https://redis.io/docs/latest/develop/data-types/streams/)
- [Redis Persistence 공식 문서](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)

## 적용한 Reliable Queue 원칙

List의 `BLPOP`은 가져가는 순간 항목이 사라져 Worker 종료 시 작업이 유실된다.
Processing Queue, ACK, 미완료 작업 재처리, DLQ라는 참고자료의 원칙을 Redis
Streams Consumer Group으로 구현했다.

| 역할 | Stream | Consumer Group |
|---|---|---|
| 추론 작업 | `pneumonia:tasks` | `pneumonia-workers` |
| 추론 결과 저장 | `pneumonia:results` | `pneumonia-api` |
| 작업 DLQ | `pneumonia:tasks:dlq` | 없음 |
| 결과 DLQ | `pneumonia:results:dlq` | 없음 |

Consumer Group은 `0-0`에서 `MKSTREAM`으로 생성하므로 그룹 생성 전 backlog도
처리한다. Redis 재시작이나 전체 데이터 손실로 `NOGROUP`이 발생하면 실행 중인
Consumer가 그룹을 다시 만든다.

## 처리와 ACK 경계

Worker는 Result Stream 기록, `inference_done` 상태, 실시간 Pub/Sub 알림,
Task `XACK/XDEL`을 하나의 Redis transaction으로 실행한다. 따라서 Result
Stream에 결과가 기록되지 않은 작업은 ACK되지 않는다.

Result Consumer는 DB를 먼저 커밋한 뒤 `done` 상태, 완료 Pub/Sub 알림, 안전한
락 해제, Result `XACK/XDEL`을 Redis transaction으로 실행한다. DB 커밋 뒤
Redis transaction이 실패해도 다음 전달에서 DB 유니크 제약과 멱등 저장이
기존 행을 반환한다.

Pub/Sub은 3초 내 빠른 HTTP 응답을 위한 알림일 뿐 신뢰성의 근거가 아니다.
구독자가 메시지를 놓치거나 FastAPI가 재시작돼도 Result Stream의 Pending
항목이 DB 저장을 완료한다.

## 재처리 정책

- Task Pending: idle 60초 후 `XAUTOCLAIM`
- Task: 최대 3회 처리, 실패 후 1·2·4초 backoff, 마지막에 Task DLQ
- Result Pending: idle 30초 후 `XAUTOCLAIM`
- DB 저장: 전달 횟수 10회부터 Result DLQ
- 형식이 잘못된 Task/Result: 처리하지 않고 해당 DLQ로 이동
- 모든 Consumer 이름: hostname, PID 기반으로 고유 생성

Worker가 추론 도중 종료되면 해당 entry는 Pending에 남는다. 다른 Worker가
60초 뒤 회수하며 Pending 전달 횟수를 실제 attempt에 반영한다.

## 공개 API

```text
POST /api/v1/medical-records/{record_id}/predictions
  200  DB 캐시 또는 3초 안에 저장 완료
  202  처리 중 + job_id + poll_url
  503  캐시가 없는 신규 작업인데 Redis 사용 불가

GET /api/v1/predictions/jobs/{job_id}
  queued | processing | retrying | done | failed
```

Redis 장애 중에도 `(xray_image_id, ai_model)` DB 캐시는 Redis에 접근하기 전에
조회하므로 `200`을 반환한다.

## Redis 영속성 범위

Compose의 Redis는 named volume `/data`, `appendonly yes`,
`appendfsync everysec`, `restart: unless-stopped`를 사용한다. AOF everysec는
성능과 내구성의 절충이며 장애 시 최대 약 1초 분량을 잃을 수 있다.

같은 호스트의 Redis 데이터 볼륨까지 함께 손실되는 장애와 Sentinel/Cluster
기반 자동 failover는 이번 과제 범위 밖이다.
