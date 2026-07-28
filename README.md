# AI Health

흉부 X-ray 기반 폐렴 예측과 환자·진료기록 관리를 제공하는 사내 의료
백오피스입니다. FastAPI는 인증, 환자 관리, 예측 요청과 상태 조회를 담당하고,
약 609MB의 PyTorch 앙상블 모델은 별도 AI Worker가 소유합니다.

초기에는 Redis List와 Pub/Sub으로 API와 Worker를 분리했습니다. 최종
구현에서는 작업 유실과 결과 저장 실패를 복구할 수 있도록 Task/Result 전달을
Redis Streams Consumer Group으로 변경했습니다. Pub/Sub은 제거하지 않고
3초 이내의 빠른 HTTP 응답을 위한 실시간 알림으로만 사용합니다.

> 이 프로젝트의 예측 결과는 교육용이며 의료 진단을 대신하지 않습니다.

## 1. Team Rule 정의

팀 프로젝트를 안정적으로 진행하기 위해 다음 규칙을 정했습니다.

| 규칙 | 내용 |
|---|---|
| 코어타임 | 매일 15:00~16:20에 진행 상황과 문제를 공유 |
| 1일 1커밋 | 각자의 작업 브랜치에서 매일 의미 있는 단위로 커밋 |
| 배려하는 표현 | 코드와 사람을 분리해 피드백하고 감정적인 표현을 피함 |
| 적극적인 회의 | 막힌 부분과 설계 의견을 숨기지 않고 바로 공유 |
| Issue 단위 작업 | 요구사항과 담당자를 GitHub Issue로 명확히 구분 |
| PR 리뷰 | 작업 브랜치에서 `dev`로 바로 push하지 않고 PR을 통해 병합 |
| 실행 가능한 `dev` | 병합 전 충돌, 환경 설정, API 동작을 확인 |

회의에서는 구현 결과만 공유하지 않고 다음 항목도 함께 확인했습니다.

- API 요청·응답 계약이 프론트엔드와 일치하는지
- DB 모델 변경 시 Alembic migration이 포함됐는지
- `pyproject.toml` 변경 시 `uv.lock`도 함께 갱신됐는지
- AI 추론이 FastAPI 요청 처리와 분리돼 있는지
- 다중 Worker와 장애 상황에서 작업이 중복되거나 유실되지 않는지

## 2. 사용자 요구사항 정의

### 사용자와 권한

| 역할 | 설명 | 주요 권한 |
|---|---|---|
| `pending` | 가입 후 관리자 승인 대기 | 로그인과 내 정보 관리 |
| `staff` | 승인된 사내 사용자 | 환자·진료기록·AI 예측 |
| `admin` | 관리자 | `staff` 기능과 사용자 역할 관리 |

부서는 `medical`, `dev`, `research`, 성별은 `male`, `female` 값을 사용합니다.

### 기능 요구사항

| 영역 | 요구사항 |
|---|---|
| 인증 | 회원가입, 로그인, Access Token 갱신, 로그아웃 |
| 내 정보 | 조회, 부분 수정, 비밀번호 변경, 회원 탈퇴 |
| 관리자 | 사용자 목록·검색·부서 필터, 역할 승인·변경 |
| 환자 | 등록, 목록·검색·필터, 상세, 수정, 삭제 |
| 진료기록 | 환자별 목록, 상세, X-ray를 포함한 진료기록 등록 |
| AI 예측 | 저장된 X-ray로 폐렴 여부와 confidence 예측 |
| 예측 상태 | `queued`, `processing`, `retrying`, `done`, `failed` 조회 |
| 결과 조회 | 진료기록별 저장된 예측 결과를 최신순으로 조회 |
| 중복 방지 | 같은 X-ray·모델 요청은 하나의 작업과 하나의 DB 결과만 생성 |
| 장애 복구 | Worker나 API가 종료돼도 미완료 작업과 결과 저장을 재개 |

### 비기능 요구사항

| 항목 | 적용 기준 |
|---|---|
| 보안 | Argon2 비밀번호 해시, JWT, 역할 기반 접근 제어 |
| 응답성 | 예측이 3초 안에 끝나면 `200`, 아니면 `202`로 비동기 전환 |
| 확장성 | Consumer Group과 Worker 프로세스 수평 확장 |
| 멱등성 | X-ray·모델 및 `job_id` DB 유니크 제약 |
| 내구성 | Redis AOF, named volume, Pending/ACK 처리 |
| 복구 | `XAUTOCLAIM`, 재시도, Task/Result DLQ |
| 관측성 | `job_id` 중심 JSON 로그와 대기·추론·전체 처리시간 |
| 재현성 | `pyproject.toml`과 `uv.lock`으로 설치 버전 고정 |

## 3. API 명세서 작성

### 공통 규칙

| 항목 | 기준 |
|---|---|
| API prefix | `/api/v1` |
| JSON 요청·응답 | `application/json` |
| 로그인 요청 | `application/x-www-form-urlencoded` |
| 이미지 업로드 | `multipart/form-data` |
| Access Token | `Authorization: Bearer <access_token>` |
| Refresh Token | HTTP-only, SameSite=Lax Cookie |
| 날짜 | ISO 8601 |
| 오류 | `{"detail": "오류 내용"}` |

### Endpoint

| 영역 | Method | Endpoint | 권한 | 설명 |
|---|---|---|---|---|
| 인증 | `POST` | `/api/v1/users/signup` | 공개 | 회원가입, 기본 역할 `pending` |
| 인증 | `POST` | `/api/v1/users/login` | 공개 | Access/Refresh Token 발급 |
| 인증 | `POST` | `/api/v1/users/refresh` | Refresh Cookie | Access Token 갱신 |
| 인증 | `POST` | `/api/v1/users/logout` | 로그인 | Refresh Cookie 삭제 |
| 내 정보 | `GET` | `/api/v1/users/me` | 로그인 | 내 정보 조회 |
| 내 정보 | `PATCH` | `/api/v1/users/me` | 로그인 | 부서·연락처 부분 수정 |
| 내 정보 | `PATCH` | `/api/v1/users/me/password` | 로그인 | 비밀번호 변경 |
| 내 정보 | `DELETE` | `/api/v1/users/me` | 로그인 | 회원 탈퇴 |
| 관리자 | `GET` | `/api/v1/admin/users` | `admin` | 사용자 검색·부서 필터 |
| 관리자 | `PATCH` | `/api/v1/admin/users/role` | `admin` | 역할 승인·변경 |
| 환자 | `POST` | `/api/v1/patients` | `staff`, `admin` | 환자 등록 |
| 환자 | `GET` | `/api/v1/patients` | 로그인 | 이름·성별·나이 필터 |
| 환자 | `GET` | `/api/v1/patients/{patient_id}` | 로그인 | 환자 상세 |
| 환자 | `PATCH` | `/api/v1/patients/{patient_id}` | 로그인 | 이름·연락처 수정 |
| 환자 | `DELETE` | `/api/v1/patients/{patient_id}` | 로그인 | 환자 삭제 |
| 진료기록 | `POST` | `/api/v1/medical-records` | `staff`, `admin` | X-ray 포함 진료기록 등록 |
| 진료기록 | `GET` | `/api/v1/patients/{patient_id}/medical-records` | 로그인 | 환자별 진료기록 |
| 진료기록 | `GET` | `/api/v1/medical-records/{record_id}` | 로그인 | 진료기록 상세 |
| 예측 | `POST` | `/api/v1/medical-records/{record_id}/predictions` | `staff`, `admin` | AI 예측 요청 |
| 예측 | `GET` | `/api/v1/predictions/jobs/{job_id}` | `staff`, `admin` | 작업 상태 조회 |
| 예측 | `GET` | `/api/v1/medical-records/{record_id}/predictions` | `staff`, `admin` | 결과 목록 |

실행 후 전체 API 명세는 `http://localhost:8000/docs`에서 확인할 수 있습니다.

### 인증 계약

회원가입 비밀번호는 8~20자이며 대문자, 소문자, 숫자, 특수문자를 각각 하나
이상 포함해야 합니다. 이메일과 휴대폰 번호는 중복될 수 없습니다.

```json
{
  "email": "user@example.com",
  "password": "Password1!",
  "name": "홍길동",
  "phone_number": "01012345678",
  "gender": "male",
  "department": "medical"
}
```

로그인에서는 OAuth2 form의 `username` 필드에 이메일을 입력합니다.

```bash
curl -X POST http://localhost:8000/api/v1/users/login \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d 'username=user@example.com&password=Password1!'
```

성공하면 Access Token을 응답 본문으로, Refresh Token을 HTTP-only Cookie로
반환합니다. 비밀번호와 `hashed_password`는 어떤 응답에도 포함하지 않습니다.

### 진료기록과 X-ray 계약

```bash
curl -X POST http://localhost:8000/api/v1/medical-records \
  -H 'Authorization: Bearer <access_token>' \
  -F 'patient_id=1' \
  -F 'chart_number=CHART-2026-001' \
  -F 'symptoms=기침과 흉부 통증' \
  -F 'xray_image=@test.png'
```

허용 확장자는 `.jpg`, `.jpeg`, `.png`입니다. 서버는 UUID 기반 파일명을 생성해
`media/xray/`에 저장하고 `/media/xray/<filename>` URL을 반환합니다.

### 폐렴 예측 계약

POST 요청에는 이미지나 모델 파일을 다시 보내지 않습니다. `record_id`로 서버에
저장된 최신 X-ray를 조회합니다.

```text
POST /api/v1/medical-records/{record_id}/predictions
```

3초 안에 완료되거나 DB 캐시가 있으면:

```json
{
  "status": "done",
  "cached": false,
  "job_id": "32-character-job-id",
  "result": {
    "id": 7,
    "record_id": 7,
    "is_pneumonia": true,
    "confidence": 0.9698,
    "heatmap_url": null,
    "ai_model": "pneumonia_ensemble_v1",
    "created_at": "2026-07-28T18:32:33"
  }
}
```

3초를 초과하면:

```json
{
  "status": "queued",
  "cached": false,
  "job_id": "32-character-job-id",
  "poll_url": "/api/v1/predictions/jobs/32-character-job-id"
}
```

클라이언트는 `poll_url`을 1초 간격으로 조회하고 `done` 또는 `failed`에서
중단합니다.

| 상태 코드 | 조건 |
|---|---|
| `200` | DB 캐시 또는 3초 안에 완료된 새 추론 |
| `202` | 계속 처리 중 |
| `401` | 인증 실패 |
| `403` | 승인되지 않은 사용자 |
| `404` | 진료기록 또는 작업 없음 |
| `422` | X-ray가 없거나 요청 검증 실패 |
| `503` | 캐시가 없는 신규 요청인데 Redis 사용 불가 |

Redis 장애 중에도 동일 X-ray·모델 결과가 MySQL에 저장돼 있으면 캐시를 먼저
조회해 `200`으로 반환합니다.

## 4. Git & GitHub Branch 전략 구성

프로젝트 규모에 맞춘 간소화 Git Flow를 사용합니다. 모든 작업은 GitHub Issue
번호를 기준으로 추적하며, 기능 코드를 `main`이나 `dev`에 직접 push하지
않습니다.

```text
main                              안정화된 release 브랜치
 └─ dev                           개발 통합·검증·자동 배포 브랜치
     ├─ 108                       Issue #108 작업 브랜치
     ├─ fix/*                     긴급 회귀 수정 브랜치
     └─ advanced_redis_impl/*     Redis 신뢰성 보완 브랜치
```

| 브랜치 | 역할 | 병합 대상 |
|---|---|---|
| `main` | 단계별 QA를 통과한 안정 release만 보관 | - |
| `dev` | 기능 통합, CI, 개발 서버 자동 배포 | `main` |
| Issue 번호 | 하나의 Issue 범위를 독립적으로 구현 | `dev` |
| `fix/*` | 배포·의존성·회귀 수정 | `dev` |

### Issue부터 PR 병합까지 6단계

1. 구현할 작업을 GitHub Issue로 등록하고 번호를 발급받습니다.
2. 최신 `dev`에서 Issue 번호와 동일한 브랜치를 생성합니다.
3. Issue 범위만 구현·테스트한 뒤 원격 작업 브랜치에 push합니다.
4. base를 `dev`로 지정해 PR을 생성합니다.
5. PR 본문에 `#이슈번호`를 기록해 코드구현과 요구사항을 연결합니다.
6. CI와 리뷰를 통과하면 원격 저장소의 `dev`에 merge합니다.

예를 들어 Issue `#108`의 흐름은 다음과 같습니다.

```text
Issue:     #108
Branch:    108
PR base:   dev
PR body:   #108 + (원한다면 부가적인 내용 더 작성해도 좋다.)
Merge:     origin/108 → origin/dev
```

Issue 번호와 `#이슈번호` 사용은 팀 운영 규칙입니다. 현재 GitHub Actions가
이 형식을 자동으로 강제하지 않으므로 PR 작성자와 리뷰어가 함께 확인합니다.

### `main`은 `dev`의 release 브랜치

일반 작업은 모두 `dev`에 병합합니다. `main`은 일상적인 개발 통합 브랜치로
사용하지 않고, 다음 4가지 조건을 만족한 안정 버전만 `dev → main` release
PR로 승격합니다.

1. 해당 단계의 요구사항 구현 완료
2. 코드 리뷰와 CI 통과
3. 기능·회귀·장애 복구 QA 완료
4. `dev` 개발 서버 배포와 Healthcheck 성공

현재 GitHub Actions의 자동 배포 대상은 Tailscale MacBook의 개발 검증 환경인
`dev`입니다. `main`은 안정 release 이력을 보관하지만, `main`을 AWS나 별도 운영
환경에 자동 배포하는 Workflow는 구현하지 않았습니다.

### `advanced_redis_impl` 스택형 변경

Redis 신뢰성 보완은 의존성이 있는 변경을 한 PR에 몰아넣지 않고 3개의 스택형
변경 단위로 나눴습니다.

```text
advanced_redis_impl/redis-lock-idempotency
  └─ advanced_redis_impl/task-contract-observability
      └─ advanced_redis_impl/reliable-streams
```

- 1단계: 원자적 락, X-ray 기준 캐시, DB 유니크 제약
- 2단계: 공용 메시지 계약, 구조화 로그, Worker 의존성 분리
- 3단계: Streams, Consumer Group, Pending 회수, 재시도, DLQ

각 브랜치는 앞 단계가 `dev`에 병합된 뒤 최신 `dev`에 맞춰 리뷰했습니다.

### GitHub Actions 2개 구성과 사용

| Workflow | Trigger | 목적 |
|---|---|---|
| `CI` | 모든 branch push, `dev`·`main` 대상 PR | 설치 가능 여부와 FastAPI 기본 구조 검증 |
| `Deploy dev` | `dev` push, 수동 실행 | Tailscale MacBook 개발 환경 자동 배포 |

CI는 다음 5단계로 실행됩니다.

1. GitHub 저장소 checkout
2. uv `0.11.30`과 Python `3.14.4` 준비
3. `uv sync --locked`로 lock 파일 기준 설치
4. `app`, `worker` Python source compile
5. FastAPI route smoke test

작업 브랜치를 push하거나 PR을 갱신하면 CI 결과를 먼저 확인합니다. 설치 단계에서
실패하면 `pyproject.toml`과 `uv.lock`, compile 단계에서 실패하면 Python 문법과
import, route 단계에서 실패하면 FastAPI router 등록을 우선 점검합니다.

`dev`에 PR이 merge되면 CI와 함께 개발 배포가 실행됩니다. 배포의 핵심
7단계는 다음과 같습니다.

1. self-hosted Runner의 배포 폴더가 깨끗한지 확인
2. `origin/dev`를 Fast-forward하고 `uv sync --locked` 실행
3. Alembic `upgrade head` 적용
4. FastAPI와 AI Worker 설치·재시작
5. 원격 `/healthcheck` 응답 확인
6. Redis `appendonly=yes`, `appendfsync=everysec` 확인
7. Worker `stream_waiting` 로그와 Task/Result Consumer Group 확인

배포 실패 시 GitHub Actions에서 처음 실패한 step을 확인합니다. FastAPI가
준비되지 않으면 Web error log를, Worker가 준비되지 않으면 Worker log와 모델
번들 위치를, 마지막 검증에서 실패하면 Redis AOF와
`pneumonia-workers`·`pneumonia-api` Group을 확인합니다. 수동 재검증이 필요한
경우 `Deploy dev`의 `workflow_dispatch`를 사용합니다.

배포에는 다음 4가지 조건이 필요합니다.

1. `ai-health` label의 macOS ARM64 self-hosted Runner가 online일 것
2. 배포 폴더에 미커밋 변경이 없을 것
3. Tailscale 네트워크와 Homebrew Redis를 사용할 수 있을 것
4. `pneumonia_ensemble_v1` 모델 번들이 배포 서버에 설치돼 있을 것

### 의존성 lock 관리

의존성을 수정할 때는 `pyproject.toml`과 `uv.lock`을 같은 PR에 포함합니다.

```bash
uv lock
uv lock --check
uv sync --locked
git add pyproject.toml uv.lock
```

`uv sync --locked`는 lock 파일을 자동 수정하지 않으므로 두 파일이 다르면 CI와
배포가 실패합니다.

## 5. 프로젝트 세팅

### 기술 스택

| 구분 | 기술 |
|---|---|
| Frontend | HTML, CSS, Vanilla JavaScript |
| Backend | Python 3.13+, FastAPI, Pydantic |
| ORM/Migration | SQLAlchemy 2, Alembic |
| Database | MySQL 8 |
| DB 확인 도구 | DBeaver |
| AI | PyTorch, TorchVision, ConvNeXt-Tiny, EfficientNet-B0 |
| Messaging | Redis 8 Streams, Consumer Group, Pub/Sub |
| Infra | Docker Compose, uv, GitHub Actions, Tailscale |

### 디렉터리 구조

```text
.
├── app/
│   ├── apis/           # FastAPI endpoint
│   ├── core/           # 환경설정, DB, Redis, JWT
│   ├── models/         # SQLAlchemy ORM
│   ├── repositories/   # DB 접근
│   ├── schemas/        # 요청·응답 모델
│   └── services/       # 비즈니스 로직, Result Consumer
├── worker/             # AI 모델과 Redis Streams Worker
├── shared/             # API·Worker 공용 메시지 계약
├── static/             # 웹 화면
├── media/              # 업로드된 X-ray
├── alembic/            # DB migration
├── tests/              # 단위·Redis 통합 테스트
├── scripts/            # 배포 환경 설치·실행
├── docker-compose.yml
├── pyproject.toml
└── uv.lock
```

### 의존성 분리

`pyproject.toml`은 이미지 용량과 역할 분리를 위해 세 그룹을 사용합니다.

| 그룹 | 포함 내용 |
|---|---|
| `app` | FastAPI, SQLAlchemy, Alembic, asyncmy, Redis asyncio |
| `ai` | PyTorch, TorchVision, NumPy, Pillow, Redis sync Client |
| `dev` | pytest |

FastAPI 이미지에는 AI 패키지를 넣지 않고, Worker 이미지에는 FastAPI와 MySQL
Client를 넣지 않습니다.

### 환경변수

```bash
cp .env.example .env
```

```dotenv
DB_HOST=localhost
DB_PORT=3306
DB_USER=ozcoding
DB_PASSWORD=change-me
DB_ROOT_PASSWORD=change-root-password
DB_NAME=ai_health

JWT_SECRET_KEY=change-to-a-long-random-value
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
REFRESH_TOKEN_EXPIRE_DAYS=7
```

JWT Secret은 다음과 같이 생성할 수 있습니다.

```bash
openssl rand -hex 32
```

`.env`와 실제 비밀번호는 Git에 커밋하지 않습니다.

### DBeaver 연결과 DB 검증

DBeaver는 애플리케이션 실행에 필요한 dependency가 아니라 MySQL schema와 실제
저장 결과를 확인하는 개발 도구입니다. 이 프로젝트에서는 다음 4가지 목적으로
사용했습니다.

1. MySQL 접속과 `ai_health` database 연결 확인
2. 업무 테이블 5개와 `alembic_version` 생성 확인
3. PK·FK·`ON DELETE CASCADE/SET NULL` 관계 확인
4. AI 예측 결과와 2개의 유니크 제약 확인

DBeaver의 새 MySQL Connection에는 `.env`와 동일한 값을 입력합니다.

| DBeaver 항목 | 입력 기준 |
|---|---|
| Host | `DB_HOST` |
| Port | `DB_PORT` |
| Database | `DB_NAME` |
| Username | `DB_USER` |
| Password | 로컬 `.env`의 `DB_PASSWORD` |

실제 비밀번호나 JWT Secret은 DBeaver 화면 캡처, README, Issue, PR에 남기지
않습니다. Docker Compose 환경에서는 호스트 Mac에서 노출된 `DB_PORT`로
접속하고, 원격 개발 서버는 허용된 Tailscale 네트워크 안에서만 접속합니다.

Migration 적용 후 DBeaver에서 확인할 대상은 다음 6개입니다.

```text
1. users
2. patients
3. medical_records
4. xray_images
5. ai_analysis_results
6. alembic_version
```

| ERD | X-ray Foreign Key |
|---|---|
| ![DBeaver ERD](docs/images/dbeaver_diagram.png) | ![X-ray Foreign Key](docs/images/xray_images_foreign_keys.png) |

| Alembic revision 생성 | Alembic upgrade 적용 |
|---|---|
| ![Alembic revision](docs/images/alembic_revision.png) | ![Alembic upgrade](docs/images/alembic_upgrade.png) |

### DB 모델과 Migration

| 테이블 | 역할 |
|---|---|
| `users` | 사용자, 부서, 역할, 비밀번호 해시 |
| `patients` | 환자 기본 정보 |
| `medical_records` | 환자의 진료기록 |
| `xray_images` | 진료기록의 X-ray와 업로더 |
| `ai_analysis_results` | AI 모델의 예측 결과 |

주요 관계:

```text
patients
  └─ medical_records
      ├─ xray_images
      └─ ai_analysis_results

users
  └─ xray_images.uploader_id
```

`ai_analysis_results`에는 다음 유니크 제약이 있습니다.

```text
(xray_image_id, ai_model)
job_id
```

기존 결과는 해당 진료기록의 최신 X-ray로 백필하고, 중복 결과는 최신 행을
유지한 뒤 제약을 적용했습니다.

```bash
uv run alembic upgrade head
uv run alembic current
```

현재 migration head는 `c1a7f30d9e42`입니다.

모델을 변경해 새 migration을 만들 때:

```bash
uv run alembic revision --autogenerate -m "describe schema change"
uv run alembic upgrade head
```

새 ORM 모델 파일은 `app/models/__init__.py`에서 import해야 Alembic이
`Base.metadata`를 통해 인식합니다. 여러 작업 브랜치에서 migration을 동시에
생성해 head가 갈라졌다면 다음 순서로 확인하고 병합합니다.

```bash
uv run alembic heads
uv run alembic merge -m "merge migration heads" \
  <revision_id_1> <revision_id_2>
uv run alembic upgrade head
```

아직 공유되지 않은 개인 migration이라면 최신 `dev`의 migration을 먼저 적용한
뒤 자신의 revision을 다시 생성하는 편이 이력을 더 단순하게 유지합니다.

### AI 모델 번들

모델 파일은 GitHub 파일 제한과 이미지 용량 때문에 저장소에 포함하지 않습니다.

```text
worker/models/pneumonia_ensemble_v1/
├── manifest.json
├── rank_reference_oof.npz
├── convnext_tiny_fold0.pt ... fold4.pt
├── efficientnet_b0_fold0.pt ... fold4.pt
└── competition_reference/
    └── exp132_contrast_drop_test_0267_submit.csv
```

총 10개의 checkpoint, 약 609MiB를 Worker 시작 시 한 번 로드합니다.
각 파일의 크기와 SHA-256은 `manifest.json`에 기록되어 있어 전달받은 모델
파일의 누락이나 손상을 확인할 수 있습니다.

#### 모델 사양

| 항목 | 사양 |
|---|---|
| 모델 식별자 | `pneumonia_ensemble_v1` |
| 목적 | 흉부 X-ray의 `NORMAL(0)`·`PNEUMONIA(1)` 이진 분류 |
| 입력 | RGB 3채널, 224×224 |
| 정규화 | ImageNet mean `(0.485, 0.456, 0.406)`, std `(0.229, 0.224, 0.225)` |
| 첫 번째 모델군 | ConvNeXt-Tiny 5-fold, checkpoint 5개 |
| 두 번째 모델군 | EfficientNet-B0 5-fold, checkpoint 5개 |
| 분류 Head | 각 backbone의 마지막 계층을 2-class Linear 계층으로 교체 |
| 파라미터 | ConvNeXt-Tiny 1개 27,821,666개, EfficientNet-B0 1개 4,010,110개 |
| 전체 로드 파라미터 | 10개 모델 합계 159,158,880개 |
| Meta model | `RidgeClassifier`, `alpha=3000` |
| 최종 판정 | `decision_score >= 0.025`이면 `PNEUMONIA` |
| 실행 장치 | CUDA → Apple MPS → CPU 순서로 자동 선택 |
| 주요 출력 | `is_pneumonia`, `confidence`, `pneumonia_probability`, `decision_score` |

#### 모델이 만들어진 과정

현재 모델 번들의 checkpoint, OOF reference, manifest와 실제 추론 코드를
기준으로 확인되는 생성 과정은 다음 7단계입니다.

OOF(Out-of-Fold)는 각 이미지가 자신을 학습에 사용하지 않은 fold 모델로부터
받은 검증 예측값입니다. 학습 데이터에 대한 직접 예측보다 stacking 입력의
과적합을 줄이기 위해 사용합니다.

1. 흉부 X-ray를 RGB로 변환하고 224×224로 resize한 뒤 ImageNet 통계로
   정규화합니다.
2. ConvNeXt-Tiny와 EfficientNet-B0의 마지막 분류 계층을 2-class 출력으로
   변경합니다.
3. 두 모델군을 각각 5-fold로 학습하여 총 10개 `state_dict` checkpoint를
   생성합니다.
4. 추론할 때 각 fold의 Softmax 폐렴 확률을 평균하여 모델군별 확률
   `cnx_prob1`, `eff_prob1`을 만듭니다.
5. 두 확률로부터 확률, OOF 기준 percentile rank, class margin, uncertainty,
   예측 class를 계산하여 총 10개 stacking 특징을 만듭니다.
6. 이 10개 특징을 `RidgeClassifier`에 입력하여 `decision_score`를 계산합니다.
7. `decision_score`가 임계값 `0.025` 이상이면 폐렴, 미만이면 정상으로
   판정합니다.

```text
X-ray
  ├─ ConvNeXt-Tiny 5-fold ── 평균 확률 ─┐
  └─ EfficientNet-B0 5-fold ─ 평균 확률 ─┤
                                         ├─ 10개 stacking 특징
OOF reference ───────── percentile rank ─┘
                         ↓
                RidgeClassifier(alpha=3000)
                         ↓
              decision_score >= 0.025
                         ↓
                  NORMAL / PNEUMONIA
```

10개 stacking 특징은 다음과 같습니다.

| 구분 | 특징 |
|---|---|
| 폐렴 확률 2개 | `cnx_prob1`, `eff_prob1` |
| OOF percentile rank 2개 | `cnx_rank`, `eff_rank` |
| 두 class 확률 차이 2개 | `cnx_margin`, `eff_margin` |
| 경계 불확실성 2개 | `cnx_uncertainty`, `eff_uncertainty` |
| 모델군별 예측 class 2개 | `cnx_pred`, `eff_pred` |

단일 이미지 서비스는 함께 들어온 이미지들끼리 순위를 계산하지 않습니다.
학습 시 저장한 OOF 확률 분포 `rank_reference_oof.npz`를 경험적 누적분포로
사용하여, 한 장의 폐렴 확률이 기존 OOF 분포의 어느 percentile에 있는지
계산합니다. 따라서 요청 batch의 구성에 따라 한 이미지의 결과가 달라지는
문제를 피합니다.

`RidgeClassifier`는 확률 보정 모델이 아니므로 `decision_score`가 실제 최종
class 판정값입니다. 응답의 `pneumonia_probability`는 두 5-fold 모델군의
폐렴 확률 평균이며, `confidence`는 최종 class 방향으로 표현한 이 평균값입니다.
두 값을 임상적으로 보정된 질병 확률로 해석해서는 안 됩니다.

#### 모델 계보와 성능 기록

| 구분 | 기록 |
|---|---|
| 재현 가능한 서비스 pipeline | `EXP-56` |
| EXP-56 competition public score | `0.9583333333` |
| 최종 competition 제출물 | `EXP-132` |
| EXP-132 competition public score | `0.9663461538` |
| EXP-132 competition rank | `6` |
| 두 제출물의 차이 | test 예측 5행을 `1 → 0`으로 변경 |

`EXP-132`는 새로 학습한 별도 모델 checkpoint가 아니라 최종 competition
제출 CSV입니다. 현재 Worker는 파일명별 보정 규칙을 적용하지 않고 일반화 가능한
`EXP-56`의 10-checkpoint pipeline을 사용합니다. 위 score와 rank는 competition
기록이지 의료기관 외부 검증이나 임상 성능을 의미하지 않습니다.

현재 번들에는 서비스 추론을 재현하는 데 필요한 checkpoint, meta model 계수,
OOF reference와 전처리 정보가 포함되어 있습니다. 반면 원본 학습 dataset의
정의, fold 생성 seed, optimizer, learning rate, batch size, epoch, augmentation,
학습 장비와 학습 script는 포함되어 있지 않습니다. 따라서 현재 자료로 동일한
추론 결과는 재현할 수 있지만 처음부터 동일한 모델을 재학습하는 것까지는
재현할 수 없습니다.

#### 모델 기능 검증 자료

기능 검증용 X-ray는 `sample_data/pneumonia_ensemble_v1/`에 포함돼 있습니다.

| 파일 | 내용 |
|---|---|
| `normal_*.png` | NORMAL 샘플 5장 |
| `pneumonia_*.png` | PNEUMONIA 샘플 5장 |
| `samples_manifest.csv` | 원본 파일, 정답, OOF 확률, 난이도 |
| `service_predictions.csv` | 현재 서비스 추론 코드의 검증 결과 |

각 클래스에는 모델이 명확하게 구분한 `high`, 중간 수준의 `moderate`, 상대적으로
경계에 가까운 `boundary` 사례가 포함됩니다. 파일명의 클래스 표시는 QA 정답
확인용이며 모델은 파일명을 입력 특성으로 사용하지 않습니다.

## 6. API 및 AI Worker 코드 작성 후 Branch 전략을 통한 코드 병합

### Backend 계층 분리

```text
Client
  → API Router
  → Service
  → Repository
  → SQLAlchemy Model
  → MySQL
```

| 계층 | 책임 |
|---|---|
| `apis` | HTTP method, URL, 인증·권한, 상태 코드 |
| `schemas` | 요청·응답 검증과 API 계약 |
| `services` | 업무 규칙과 transaction 흐름 |
| `repositories` | DB 조회·생성·수정·삭제 |
| `models` | 테이블, FK, unique constraint |
| `core` | 환경 설정, DB session, Redis Client, JWT |

인증, 환자, 진료기록, 예측 기능을 독립 브랜치에서 구현한 뒤 `dev` PR로
병합했습니다. 프론트엔드는 템플릿의 임의 경로가 아니라 실제 FastAPI
Method·Endpoint와 응답 계약을 기준으로 연결했습니다.

### API와 Worker의 공용 작업 계약

분산 환경에서는 Python 함수를 직접 전달하지 않고 검증 가능한 메시지를
전달합니다. `shared/task_contract.py`를 두 프로세스가 함께 사용합니다.

```json
{
  "schema_version": "1",
  "job_id": "32-character-job-id",
  "task_name": "predict_pneumonia",
  "record_id": 7,
  "xray_image_id": 19,
  "image_url": "/media/xray/example.png",
  "ai_model": "pneumonia_ensemble_v1",
  "created_at": "2026-07-28T00:00:00+00:00",
  "attempt": 1
}
```

Worker는 메시지 진입 시 다음을 검증합니다.

- 지원하는 `schema_version`인지
- `job_id` 형식이 올바른지
- `task_name`이 등록된 handler인지
- `record_id`, `xray_image_id`가 양수인지
- `created_at`이 ISO 8601인지
- `attempt`가 유효한지

요청 당시의 `xray_image_id`와 `image_url`을 메시지에 고정하므로, 처리 중 새
X-ray가 등록돼도 Worker가 다른 이미지를 추론하지 않습니다. Worker는 MySQL을
직접 조회하거나 결과를 저장하지 않습니다.

### AI Worker

Worker는 다음 두 모델 계열의 5개 fold 결과를 사용합니다.

- ConvNeXt-Tiny 5개 checkpoint
- EfficientNet-B0 5개 checkpoint

모델은 프로세스 시작 시 한 번 로드하고 한 Worker 안에서는 순차 추론합니다.
CPU·메모리 중심 작업이므로 asyncio로 동시 추론하지 않고 Worker 프로세스를
추가해 처리량을 늘립니다.

```bash
docker compose up -d --scale ai-worker=2 ai-worker
```

각 Worker는 모델을 별도로 적재하므로 Worker 수를 결정할 때 메모리 사용량도
함께 고려해야 합니다.

### 구조화 로그

Worker 로그는 한 줄 JSON이며 다음 필드를 포함합니다.

```text
timestamp, level, service, event, job_id, record_id,
xray_image_id, ai_model, attempt, consumer
```

성능 확인을 위해 다음 시간을 분리해 기록합니다.

- `queue_wait_seconds`: 작업 생성부터 Worker 처리 시작까지
- `inference_seconds`: 실제 모델 추론 시간
- `total_seconds`: 대기와 추론을 합한 시간

## 7. 아키텍처 설계 및 적용

### 최종 구성

```mermaid
flowchart LR
    User[브라우저] -->|예측 요청| API[FastAPI]
    API -->|캐시 조회| DB[(MySQL)]
    API -->|SET NX EX · Job Hash · XADD| Redis[(Redis)]
    Redis -->|XREADGROUP<br/>pneumonia:tasks| Worker[AI Worker]
    Worker --> Model[PyTorch Ensemble]
    Worker -->|XADD Result 후<br/>Task XACK| Redis
    Redis -->|XREADGROUP<br/>pneumonia:results| Consumer[FastAPI Result Consumer]
    Consumer -->|멱등 저장| DB
    Consumer -->|Job done · 락 해제<br/>Result XACK · PUBLISH| Redis
    Redis -. 실시간 완료 알림 .-> API
    API -->|200 또는 202| User
    User -->|상태 폴링| API
```

### 전체 처리 순서

1. FastAPI가 진료기록과 최신 X-ray 존재 여부를 확인합니다.
2. `(xray_image_id, ai_model)` 기준 MySQL 캐시를 먼저 조회합니다.
3. 캐시가 없으면 `SET key job_id NX EX 600`으로 중복 락을 획득합니다.
4. Job Hash를 `queued`로 생성하고 결과 Pub/Sub 채널을 먼저 구독합니다.
5. `XADD pneumonia:tasks`로 작업 메시지를 등록합니다.
6. Worker가 `XREADGROUP`으로 작업을 가져와 `processing`으로 변경합니다.
7. 모델 추론 후 `XADD pneumonia:results`와 Task `XACK/XDEL`을 하나의 Redis
   transaction으로 실행합니다.
8. FastAPI 내부 Result Consumer가 결과를 읽어 MySQL에 멱등 저장합니다.
9. DB commit 후 Job `done`, 락 해제, 완료 `PUBLISH`, Result `XACK/XDEL`을
   Redis transaction으로 실행합니다.
10. POST 요청은 완료 알림을 최대 3초 기다리고 `200` 또는 `202`를 반환합니다.

### Streams와 Pub/Sub

| 구분 | Redis Streams | Redis Pub/Sub |
|---|---|---|
| 목적 | 작업과 결과의 신뢰성 있는 전달 | 현재 HTTP 요청에 완료를 빠르게 알림 |
| 보존 | ACK 전까지 Pending 추적 | 구독자가 없으면 유실 |
| 소비 | Consumer Group이 Worker 간 분배 | 모든 현재 구독자에게 전송 |
| 복구 | `XAUTOCLAIM`, 재전달, DLQ | 복구 기능 없음 |
| 사용 키 | Task/Result Stream | `pneumonia:result:{job_id}` |
| 신뢰성 기준 | 사용 | 사용하지 않음 |

초기 Redis List의 `RPUSH/BLPOP`은 Worker가 항목을 가져간 직후 종료되면 작업이
사라집니다. 최종 구현에서는 Streams Pending과 ACK를 사용해 이 문제를
보완했습니다.

Pub/Sub은 여전히 사용합니다. 단, 구독자가 메시지를 놓쳐도 처리 결과는 Result
Stream에 남고 상태 API가 DB와 Job Hash를 조회하므로 최종 결과가 유실되지
않습니다.

### Redis 키

| 역할 | 키 | Consumer Group |
|---|---|---|
| 추론 작업 | `pneumonia:tasks` | `pneumonia-workers` |
| 추론 결과 | `pneumonia:results` | `pneumonia-api` |
| 작업 DLQ | `pneumonia:tasks:dlq` | 없음 |
| 결과 DLQ | `pneumonia:results:dlq` | 없음 |
| Job 상태 | `pneumonia:job:{job_id}` | TTL 1시간 |
| 중복 락 | `pneumonia:lock:{xray_image_id}:{ai_model}` | TTL 10분 |
| 완료 알림 | `pneumonia:result:{job_id}` | Pub/Sub channel |

Consumer Group은 `0-0`에서 `MKSTREAM`으로 생성해 그룹 생성 전 backlog도
처리합니다. Redis 재시작 등으로 `NOGROUP`이 발생하면 실행 중인 Consumer가
그룹을 다시 생성합니다.

### ACK 경계

Worker:

```text
모델 추론
→ Result Stream XADD
→ Job inference_done
→ 중간 알림 PUBLISH
→ Task XACK/XDEL
```

Result Stream에 결과가 기록되지 않으면 Task를 ACK하지 않습니다.

Result Consumer:

```text
DB 멱등 저장과 commit
→ Job done
→ 소유자 확인 락 해제
→ 완료 PUBLISH
→ Result XACK/XDEL
```

DB commit 후 Redis transaction이 실패하면 Result가 다시 전달될 수 있습니다.
이때 `(xray_image_id, ai_model)`과 `job_id` 유니크 제약이 기존 행을 반환해
중복 DB 저장을 막습니다.

### 중복 방지

기존 `GET → SET` 흐름은 두 요청이 동시에 `GET`을 통과할 수 있습니다. 이를
하나의 원자적 명령으로 변경했습니다.

```text
SET pneumonia:lock:{xray_image_id}:{ai_model} {job_id} NX EX 600
```

락 해제는 단순 `DEL`이 아니라 Lua로 현재 값이 자신의 `job_id`일 때만
삭제합니다. TTL이 지난 뒤 다른 작업이 새 락을 얻더라도 이전 작업이 그 락을
지울 수 없습니다.

### 재시도와 장애 복구

| 상황 | 정책 |
|---|---|
| Worker 처리 중 종료 | idle 60초 후 다른 Worker가 Task `XAUTOCLAIM` |
| Task 처리 실패 | 최대 3회, 1·2·4초 backoff |
| Task 최종 실패 | Task DLQ, Job `failed`, 락 해제 |
| Result Consumer 종료 | idle 30초 후 다른 API Consumer가 회수 |
| DB 저장 실패 | 전달 횟수 10회까지 재시도 |
| Result 최종 실패 | Result DLQ, Job `failed`, 락 해제 |
| 잘못된 메시지 | 검증 실패 내용을 포함해 해당 DLQ로 이동 |
| Redis 연결 실패 | Consumer 재연결과 Group 재생성 시도 |

### Redis 영속성

```text
appendonly yes
appendfsync everysec
restart: unless-stopped
/data named volume
```

AOF `everysec`는 성능과 내구성의 절충으로, 장애 시 최대 약 1초 분량이 손실될
수 있습니다. Redis 호스트와 볼륨이 동시에 손실되는 상황과 Sentinel/Cluster
자동 Failover는 과제 범위 밖입니다.

## 8. Docker 인프라 관련 파일 작성

### 서비스 구성

| 서비스 | 역할 | 주요 의존성 |
|---|---|---|
| `fastapi` | Web/API와 Result Stream Consumer | MySQL, Redis |
| `ai-worker` | Task Stream 소비와 모델 추론 | Redis, 모델, media |
| `redis` | Streams, Pub/Sub, Job Hash, Lock, DLQ | AOF volume |
| `mysql` | 사용자·환자·진료기록·예측 결과 | MySQL volume |

FastAPI와 Worker는 `media_volume`을 공유해 Worker가 업로드된 X-ray 파일을
읽습니다. 모델은 `worker/models` bind mount로 Worker에만 제공합니다.

### 이미지 구성

- FastAPI 이미지는 `app` dependency group만 설치합니다.
- Worker는 multi-stage build를 사용합니다.
- builder에서 uv로 `ai` 환경을 만듭니다.
- 최종 Worker 이미지에는 uv와 빌드 도구를 포함하지 않습니다.
- 모델 파일과 업로드 이미지, `.env`, Python cache는 build context에서
  제외합니다.

### 실행

```bash
cp .env.example .env

docker compose config --quiet
docker compose up -d mysql redis
docker compose build fastapi ai-worker
docker compose run --rm fastapi alembic upgrade head
docker compose up -d
docker compose ps
```

접속 주소:

- Web: `http://localhost:8000`
- API 문서: `http://localhost:8000/docs`
- Healthcheck: `http://localhost:8000/healthcheck`

로그:

```bash
docker compose logs -f fastapi ai-worker redis
```

다중 Worker:

```bash
docker compose up -d --scale ai-worker=2 ai-worker
```

종료:

```bash
docker compose down
```

`docker compose down -v`는 MySQL과 Redis named volume까지 삭제하므로 데이터가
필요한 환경에서는 실행하지 않습니다.

## 9. AWS 배포

> 이 프로젝트는 실제 AWS에 배포하지 않았으며, 추후 운영 환경 확장을 위한
> 아키텍처만 구상했습니다.

### 실제로 수행한 개발 서버 배포

현재 개발 배포는 Tailscale 네트워크의 macOS ARM64 self-hosted GitHub Actions
Runner를 사용했습니다. 이는 팀 개발 결과를 확인하는 환경이며 AWS 운영 환경이
아닙니다. `dev`에 PR이 병합되면 다음 8단계로 배포합니다.

```text
1. origin/dev Fast-forward
2. uv sync --locked
3. Alembic upgrade head
4. FastAPI restart
5. Redis AOF 설정
6. AI Worker 환경 설치와 restart
7. Healthcheck 및 stream_waiting 로그 확인
8. Task/Result Consumer Group 확인
```

모델 번들은 Git에 포함되지 않으므로 배포 서버에 별도로 설치합니다.

### 추후 검토할 AWS 방식 2가지

#### 1안: 단일 EC2

하나의 EC2에 FastAPI, MySQL, Redis, AI Worker를 함께 실행하는 방식입니다.
학습·시연 환경에서는 시작이 빠르고 저렴하지만, 한 호스트의 장애와 자원 부족이
4개 서비스 전체에 영향을 줄 수 있습니다.

#### 2안: 역할별 서비스 분리

API, AI Worker, MySQL, Redis, 파일 저장소를 서로 다른 관리 단위로 분리하는
방식입니다. 초기 구성과 비용은 증가하지만 각 서비스의 부하와 장애 특성에 맞춰
독립적으로 운영할 수 있습니다.

| 비교 기준 | 1안: 단일 EC2 | 2안: 역할별 서비스 분리 |
|---|---|---|
| 비용 | 초기 비용이 낮고 소규모 사용에 유리 | 관리형 서비스와 네트워크 비용 증가 |
| 구축 난이도 | Docker Compose 중심으로 단순 | IAM, VPC, 배포 단위가 늘어나 복잡 |
| 확장성 | Worker만 독립 확장하기 어려움 | API와 Worker를 각각 Auto Scaling 가능 |
| 장애 격리 | 한 호스트 장애로 4개 서비스 중단 | API·Worker·DB·Redis 장애 범위 분리 |
| 운영 부담 | OS, DB, Redis, 백업을 직접 관리 | 서비스는 많지만 RDS·ElastiCache가 일부 대행 |
| 백업·복구 | EBS·DB·Redis 복구 절차를 직접 구성 | RDS backup, Multi-AZ, S3 versioning 활용 가능 |

### 미구현 AWS 제안 아키텍처

아래 구조는 실제 구축·비용 측정·부하 테스트를 수행하지 않은 추후 활용
구상입니다.

```mermaid
flowchart LR
    User[사용자] --> ALB[Application Load Balancer]
    ALB --> API[FastAPI Service<br/>ECS 또는 EC2 ASG]
    API --> RDS[(RDS MySQL)]
    API --> Redis[(ElastiCache Redis)]
    Redis --> Worker[AI Worker Service<br/>ECS/EC2 Auto Scaling]
    Worker --> S3[(S3 X-ray/Model)]
    API --> S3
    API --> Logs[CloudWatch]
    Worker --> Logs
```

| 구성요소 | 권장 서비스 | 이유 |
|---|---|---|
| Web/API | ECS 또는 EC2 Auto Scaling Group | HTTP 부하 기준 독립 확장 |
| AI Worker | 별도 ECS Service 또는 EC2 ASG | 추론 부하와 메모리 기준 확장 |
| DB | RDS MySQL | 백업, 복구, Multi-AZ 선택 |
| Redis | ElastiCache Redis | 관리형 Redis와 장애 대응 |
| 이미지·모델 | S3 | 인스턴스 로컬 디스크 의존 제거 |
| 로그 | CloudWatch | API와 Worker의 `job_id` 로그 통합 |
| Secret | Secrets Manager 또는 Parameter Store | `.env` 배포 방지 |

API와 Worker를 분리하면 웹 요청량과 추론 대기열 길이에 따라 독립적으로
확장할 수 있습니다. Worker 장애가 API 프로세스에 직접 전파되지 않고,
배포 주기도 분리할 수 있습니다. 실제 도입 전에는 예상 요청량, 모델 메모리,
Redis Stream backlog, RDS 연결 수, 데이터 보존 기간을 기준으로 비용과
Auto Scaling 정책을 추가 검증해야 합니다.

## 10. QA 진행

Swagger는 브라우저에서 API를 직접 호출하는 수동 QA 도구로 사용했습니다. 아래
표는 Method·Endpoint별 사전 조건, 정상 결과, 대표 예외, 기대 상태 코드와
검증 방식을 실제 FastAPI 구현 기준으로 정리한 것입니다.

### 1. 인증·내 정보 API QA

| Method·Endpoint | 사전 조건 | 정상 시나리오 | 대표 예외와 기대 코드 | 검증 |
|---|---|---|---|---|
| `POST /api/v1/users/signup` | 없음 | 유효한 6개 필드로 가입 → `201`·`pending` | 이메일·연락처 중복 또는 비밀번호 규칙 위반 `400`, 형식 오류 `422` | 수동 API·DB |
| `POST /api/v1/users/login` | 활성 계정 | 이메일·비밀번호 일치 → `200`·Access Token·Refresh Cookie | 잘못된 계정 또는 비활성 계정 `401` | 수동 API·Cookie |
| `POST /api/v1/users/refresh` | 유효한 Refresh Cookie | 새 Access Token → `200` | Cookie 없음·만료·위조·잘못된 token type `401` | 수동 API |
| `POST /api/v1/users/logout` | Access Token | Refresh Cookie 삭제 → `204` | Access Token 없음·만료·위조 `401` | 수동 API·Cookie |
| `GET /api/v1/users/me` | Access Token | 현재 사용자 정보 → `200` | 인증 실패 또는 삭제된 사용자 `401` | 수동 API |
| `PATCH /api/v1/users/me` | Access Token | 부서·연락처 부분 수정 → `200` | 수정 필드 없음·연락처 중복 `400`, 형식 오류 `422` | 수동 API·DB |
| `PATCH /api/v1/users/me/password` | Access Token | 기존 비밀번호 확인 후 변경 → `204` | 기존 비밀번호 불일치·새 비밀번호 규칙 위반 `400` | 수동 API·재로그인 |
| `DELETE /api/v1/users/me` | Access Token | 계정과 Refresh Cookie 삭제 → `204` | 인증 실패 `401` | 수동 API·DB |

### 2. 관리자 API QA

| Method·Endpoint | 사전 조건 | 정상 시나리오 | 대표 예외와 기대 코드 | 검증 |
|---|---|---|---|---|
| `GET /api/v1/admin/users` | `admin` | 전체 목록, 이름·이메일 검색, 부서 필터 → `200` | 미인증 `401`, `staff/pending` 접근 `403`, 잘못된 query `422` | 관리자 UI·수동 API |
| `PATCH /api/v1/admin/users/role` | `admin` | 대상 사용자를 `pending/staff/admin`으로 변경 → `200` | 미인증 `401`, 권한 부족·본인 역할 변경 `403`, 사용자 없음 `404` | 관리자 UI·DB |

### 3. 환자 API QA

| Method·Endpoint | 사전 조건 | 정상 시나리오 | 대표 예외와 기대 코드 | 검증 |
|---|---|---|---|---|
| `POST /api/v1/patients` | `staff/admin` | 이름·나이·성별·연락처 등록 → `201` | 미인증 `401`, 등록 권한 없음 `403`, 입력 검증 실패 `422` | 환자 UI·DB |
| `GET /api/v1/patients` | 로그인 | 전체 목록과 4개 검색 조건 → `200`, 결과 없음 `[]` | `min_age > max_age` `400`, 잘못된 filter `422` | 환자 UI·수동 API |
| `GET /api/v1/patients/{patient_id}` | 로그인 | 존재하는 환자 상세 → `200` | 환자 없음 `404`, 1 미만 ID `422` | 환자 UI |
| `PATCH /api/v1/patients/{patient_id}` | 로그인 | 이름·연락처 부분 수정 → `200` | 수정 필드 없음 `400`, 환자 없음 `404`, 형식 오류 `422` | 환자 UI·DB |
| `DELETE /api/v1/patients/{patient_id}` | 로그인 | 환자·연결 DB row·X-ray 파일 삭제 → `204` | 환자 없음 `404`, 1 미만 ID `422` | 수동 API·DB·파일 |

### 4. 진료기록 API QA

| Method·Endpoint | 사전 조건 | 정상 시나리오 | 대표 예외와 기대 코드 | 검증 |
|---|---|---|---|---|
| `POST /api/v1/medical-records` | `staff/admin`, 기존 환자 | JPG·JPEG·PNG와 3개 form 필드 등록 → `201` | 미인증 `401`, 권한 부족 `403`, 빈·잘못된 이미지 `400`, 환자 없음 `404`, 차트번호 중복 `409`, 필드 누락 `422` | 진료기록 UI·DB·파일 |
| `GET /api/v1/patients/{patient_id}/medical-records` | 로그인 | 생성일 최신순 목록 → `200`, 기록 없음 `[]` | 환자 없음 `404`, 잘못된 ID `422` | 환자 상세 UI |
| `GET /api/v1/medical-records/{record_id}` | 로그인 | 최신 X-ray URL을 포함한 상세 → `200` | 진료기록 없음 `404`, 잘못된 ID `422` | 진료기록 UI |

### 5. AI 예측 API QA

| Method·Endpoint | 사전 조건 | 정상 시나리오 | 대표 예외와 기대 코드 | 검증 |
|---|---|---|---|---|
| `POST /api/v1/medical-records/{record_id}/predictions` | `staff/admin`, X-ray | 캐시 또는 3초 내 완료 `200`, 처리 중 `202` | 미인증 `401`, 권한 부족 `403`, 기록 없음 `404`, X-ray 없음 `422`, 신규 작업 중 Redis 장애 `503` | 실제 모델 E2E·Redis |
| `GET /api/v1/predictions/jobs/{job_id}` | `staff/admin`, 32자 ID | `queued/processing/retrying/done/failed`와 완료 결과 → `200` | 미인증 `401`, 권한 부족 `403`, 작업 없음 `404`, 잘못된 ID `422`, 상태 저장소 장애 `503` | 폴링 UI·Redis·DB |
| `GET /api/v1/medical-records/{record_id}/predictions` | `staff/admin` | X-ray URL과 최신순 결과 → `200`, 결과 없음 `[]` | 미인증 `401`, 권한 부족 `403`, 기록 없음 `404`, 잘못된 ID `422` | 진료기록 UI·DB |

AI 예측의 핵심 8개 시나리오는 다음과 같습니다.

1. 신규 X-ray·모델 요청은 새 Task를 만들고 `cached=false`를 반환합니다.
2. Result Consumer의 DB 저장까지 3초 안에 끝나면 POST가 `200`을 반환합니다.
3. 3초를 초과하면 `202`, `job_id`, `poll_url`을 반환합니다.
4. 상태 API에서 `queued → processing/retrying → done/failed` 전이를 확인합니다.
5. 동일 X-ray·모델을 다시 요청하면 재추론 없이 `cached=true`를 반환합니다.
6. Pub/Sub 알림을 놓쳐도 Result Stream Consumer가 DB 저장을 완료합니다.
7. 종료된 Worker의 Pending Task를 다른 Worker가 60초 후 회수합니다.
8. 동일 Result가 반복 전달돼도 유니크 제약과 멱등 저장으로 DB는 1행입니다.

### `advanced_redis_impl` 신뢰성 QA

| 체크 항목 | 구현·검증 | 결과 |
|---|---|---:|
| Redis 컨테이너 | Redis 8, Healthcheck, AOF, volume, restart | ✅ |
| FastAPI Redis Client | `redis.asyncio`, Result Consumer Group | ✅ |
| Worker Redis Client | 동기 Client, Task Consumer Group | ✅ |
| Streams + Pub/Sub | Task/Result는 Streams, 알림은 Pub/Sub | ✅ |
| 캐시 | 실제 `xray_image_id + ai_model` 기준 | ✅ |
| 중복 락 | `SET NX EX`, 소유자 비교·삭제 Lua | ✅ |
| 다중 Worker | 각 Stream entry가 한 Consumer에만 전달 | ✅ |
| Pending 복구 | Task 60초, Result 30초 `XAUTOCLAIM` | ✅ |
| 재시도·DLQ | Task 3회, Result 10회, 양쪽 DLQ | ✅ |
| 멱등 저장 | 중복 Result 전달에도 DB 한 행 | ✅ |
| 의존성 분리 | `app`, `ai`, `dev`; Worker runtime에 uv 없음 | ✅ |
| 실제 모델 | 10개 checkpoint 모델과 다중 Worker 추론 | ✅ |

### 자동 테스트

기본 테스트:

```bash
uv sync --locked
uv run python -m pytest -q \
  tests/test_redis_lock.py \
  tests/test_task_contract.py \
  tests/test_prediction_service.py \
  tests/test_result_consumer.py
```

결과:

```text
14 passed
```

Redis Streams 통합 테스트:

```bash
docker compose up -d redis
RUN_REDIS_INTEGRATION=1 uv run python -m pytest -q \
  tests/test_streams_integration.py
```

결과:

```text
5 passed
```

총 19개 테스트에서 다음을 검증했습니다.

- 동시 요청 20건이 하나의 `job_id`와 하나의 Task만 생성
- 다른 작업이 소유한 락 삭제 거부
- 20개 Stream entry가 두 Consumer에 중복 없이 분배
- 종료된 Consumer의 Pending entry를 다른 Consumer가 회수
- Result Stream 기록 성공 뒤에만 Task ACK
- 3회 실패한 Task가 DLQ와 `failed` 상태로 이동
- Redis 설정이 `appendonly=yes`, `appendfsync=everysec`

### 장애 복구 QA

Task를 Consumer가 읽고 ACK하지 않은 상태에서 Redis를 재시작했습니다.

```text
재시작 전: stream length=1, pending=1
재시작 후: stream length=1, pending=1
회수 결과: 같은 entry ID를 다른 Worker가 XAUTOCLAIM
```

같은 `job_id`의 Result를 두 번 전달한 테스트:

```text
duplicate_result_rows=1
job_status=done
result_pending=0
lock_released=true
```

따라서 Pub/Sub 메시지 유실이나 Result 중복 전달이 발생해도 최종 DB 결과는 한
행으로 유지됩니다.

### 실제 모델 E2E QA

인증된 사용자로 실제 X-ray를 등록하고 다음 전체 경로를 실행했습니다.

```text
로그인
→ 진료기록과 X-ray 등록
→ POST 예측 요청
→ Task Stream
→ AI Worker 실제 모델 추론
→ Result Stream
→ FastAPI Result Consumer
→ MySQL 저장
→ Job done
→ 동일 요청 캐시 반환
```

최근 배포 환경 검증 결과:

```text
첫 요청:        200 done, cached=false
모델:           pneumonia_ensemble_v1
예측 결과:      is_pneumonia=true
confidence:     0.9698
DB 결과 행:     1개
동일 재요청:    200 done, cached=true
중복 결과 행:   없음
```

예측 시간이 3초를 넘긴 다중 Worker 검증에서는 첫 요청이 `202 queued`를
반환했고, 상태 API에서 최종 `done`과 저장 결과를 확인했습니다.

### Docker·배포 QA

```bash
docker compose config --quiet
docker compose ps
curl --fail http://localhost:8000/healthcheck
redis-cli CONFIG GET appendonly
redis-cli CONFIG GET appendfsync
redis-cli XINFO GROUPS pneumonia:tasks
redis-cli XINFO GROUPS pneumonia:results
```

확인 결과:

- `fastapi`, `mysql`, `redis`, `ai-worker` 기동
- FastAPI Healthcheck `200`
- Worker `stream_waiting`
- `pneumonia-workers`, `pneumonia-api` Group 존재
- Redis AOF `appendonly=yes`, `appendfsync=everysec`
- GitHub Actions의 CI와 `dev` 자동 배포 성공

### 화면 QA

| 로그인 | 환자 목록 |
|---|---|
| ![로그인 화면](docs/images/7일차_login.png) | ![환자 목록](docs/images/7일차_patients.png) |

| 진료기록 | AI 예측 결과 |
|---|---|
| ![진료기록](docs/images/7일차_record_detail.png) | ![예측 결과](docs/images/7일차_predict_result.png) |


### 알려진 범위와 한계

- 모델 결과는 임상 진단이 아닌 교육용입니다.
- 포함된 X-ray 샘플은 기능 검증용이며 임상 성능 평가에 사용할 수 없습니다.
- 업로드는 확장자를 검사하며, 운영 환경에서는 MIME과 파일 내용 검사가 추가로
  필요합니다.
- 환자 삭제 시 연결된 DB row와 X-ray 파일을 함께 제거하지만, DB transaction과
  파일시스템 삭제를 하나의 원자적 transaction으로 묶지는 않습니다.
- Access Token의 즉시 폐기를 위한 denylist는 구현 범위 밖입니다.
- Redis Sentinel/Cluster와 AWS Multi-AZ 실제 구축은 설계까지만 포함합니다.
