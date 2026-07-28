# advanced_redis_impl 1단계: Redis 중복 방지와 DB 멱등성

기준 브랜치: `rohan-four@d31bd84`

참고자료: [Redis를 이용한 중복 요청 방지](https://chaechae.life/blog/redis-duplication-prevention)

## 적용 내용

- `GET` 후 `SET`하던 비원자적 흐름을 Redis `SET key value NX EX ttl` 한 번으로
  변경했다.
- 락의 값은 `job_id`이며, Lua 비교-삭제를 사용해 현재 소유자만 락을 해제한다.
- 락 범위는 진료기록이 아니라 실제 입력인
  `pneumonia:lock:{xray_image_id}:{ai_model}`이다.
- 작업에는 요청 시점의 `xray_image_id`를 고정해 넣는다. 처리 중 같은
  진료기록에 새 X-ray가 추가되어도 Worker가 다른 이미지를 추론하지 않는다.
- 결과 테이블에 `xray_image_id`, `job_id`를 추가하고
  `(xray_image_id, ai_model)`, `job_id` 유니크 제약을 적용했다.
- 유니크 제약 경쟁에서 `IntegrityError`가 발생하면 이미 커밋된 행을 조회해
  반환한다. 따라서 Result가 중복 전달되어도 결과 행은 하나다.

## 마이그레이션

기존 결과의 `xray_image_id`는 해당 진료기록의 최신 X-ray로 백필한다.
동일한 X-ray와 모델에 여러 결과가 있으면 가장 큰 결과 ID만 유지한 뒤 유니크
제약을 생성한다.

```bash
uv run alembic upgrade head
```

## 독립 검증

```bash
uv run python -m unittest tests.test_redis_lock -v
```

검증 범위:

- 동시 요청 20건 중 정확히 한 요청만 락을 획득
- 다른 `job_id`가 소유한 락 삭제 거부
- 소유자 락 해제 성공
- 이미지나 모델이 바뀌면 별도 락 사용

## 다음 브랜치에서 다룰 사항

이 브랜치는 기존 Redis List와 Pub/Sub 전달 방식을 유지한다. 메시지 계약,
구조화 로그, Worker의 DB 의존성 제거는 2단계에서, 장애 후 Pending 복구와
재시도·DLQ는 3단계에서 추가한다.
