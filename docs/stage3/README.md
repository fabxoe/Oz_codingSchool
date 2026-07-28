# Stage 3 Redis 신뢰성 보완 문서

스택형 브랜치의 리뷰 순서와 문서는 다음과 같다.

1. `stage3/redis-lock-idempotency`
   - [Redis 중복 방지와 DB 멱등성](01-redis-lock-idempotency.md)
2. `stage3/task-contract-observability`
   - [작업 계약, 관측성, 의존성 분리](02-task-contract-observability.md)
3. `stage3/reliable-streams`
   - [Redis Streams 신뢰성 보완](03-reliable-streams.md)

최종 실행 증빙은 [Stage 3 QA 결과](QA-STAGE3.md)에 정리했다.
