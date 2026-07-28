# 10. QA(Quality Assurance, 품질 보증) 진행

dev 브랜치에 반영된 기능을 기준으로 Swagger·웹 화면에서 직접 테스트하며 검증했다.

#### 1. 회원 인증(Authentication) 및 권한 관리 테스트

- **테스트 내용:** 회원가입~로그인 흐름과, 승인 대기(pending) 계정이 관리자 승인을 거쳐야 서비스를 이용할 수 있는지 확인
- **점검 결과:**
  - 이미 가입된 이메일로 재가입을 시도하면 `409 Conflict`가 반환되고, 계정 존재 여부가 로그인 실패 메시지에 노출되지 않음을 확인 (`401`, `invalid_email_or_password`로 통일된 응답)
  - `role: pending` 상태의 계정으로 `POST /api/v1/patients` 등 보호된 API를 호출하면 `403 Forbidden`으로 정확히 차단됨을 확인
  - 관리자가 `PATCH /api/v1/admin/users/role`로 권한을 `staff`로 변경한 이후에는 동일한 API가 `201 Created`로 정상 동작함을 확인

#### 2. 환자·진료기록 관리(Patient/Medical Record) 연동 테스트

- **테스트 내용:** 환자 등록, 진료기록 등록(X-ray 이미지 업로드 포함)이 DB와 올바르게 연동되는지 검증
- **점검 결과:**
  - `POST /api/v1/patients`로 이름·나이·성별·연락처를 등록하면 `201 Created`와 함께 생성된 `id`가 정상 반환됨을 확인
  - `POST /api/v1/medical-records`에 `multipart/form-data`로 X-ray 이미지를 첨부하면, 이미지가 `/media/xray/` 경로에 저장되고 응답의 `xray_image_url`로 실제 접근 가능함을 확인
  - X-ray 이미지가 없는 진료기록으로 예측을 시도하면 `422 Unprocessable Entity`와 함께 "X-ray 이미지가 없어 예측할 수 없습니다" 메시지가 반환됨을 확인

#### 3. AI 폐렴 예측(Inference) 연동 테스트

- **테스트 내용:** 업로드한 X-ray 이미지가 Redis 큐를 거쳐 AI Worker에 전달되고, 작업 상태 조회를 통해 예측 결과를 확인할 수 있는지 검증
- **점검 결과:**
  - `POST /medical-records/{id}/predictions` 신규 요청 시 `202 Accepted`와 함께 `job_id`가 발급됨을 확인
  - `GET /predictions/jobs/{job_id}`로 폴링하면 `queued → processing → done`으로 상태가 전이되고, 완료 시 `is_pneumonia`·`confidence`·`ai_model: pneumonia_ensemble_v1`이 포함된 결과가 반환됨을 확인
  - 동일 진료기록·동일 모델로 재요청하면 재추론 없이 `cached: true`와 함께 즉시 `200`으로 응답됨을 확인
  - 동일 진료기록에 짧은 간격으로 연속 요청해도 새 작업을 만들지 않고 기존 `job_id`를 그대로 반환해 중복 추론이 발생하지 않음을 확인

#### 4. Docker 인프라 및 배포 파이프라인 테스트

- **테스트 내용:** `fastapi`/`mysql`/`redis`/`ai-worker` 4개 컨테이너가 로컬 및 배포 서버에서 모두 정상 기동하는지, 배포 자동화가 실제로 동작하는지 확인
- **점검 결과:**
  - `docker compose up -d --build` 실행 후 `docker compose ps`로 4개 서비스 모두 `Up (healthy)` 상태임을 확인
  - `dev` 브랜치에 push하면 GitHub Actions 배포 워크플로우(`deploy-dev.yml`)가 배포 서버에 자동 반영되고, `/healthcheck`가 `200`을 반환하며 예측 워커 로그에 "큐 대기 시작"이 찍히는 것까지 자동 검증됨을 확인
### 3. 이전 상태로 되돌리기 (Rollback)
마지막 마이그레이션을 취소하려면 다음 명령어를 실행합니다.
```bash
uv run alembic downgrade -1
```
### 10. QA 진행

구현이 완료된 후 Swagger를 활용하여 API의 정상 동작 여부를 검증하였습니다.

- 회원가입 및 로그인 기능 테스트
- 환자 등록 및 조회 API 테스트
- 의료기록 생성 및 X-ray 이미지 업로드 테스트
- AI 분석 결과 생성 및 조회 테스트
- MySQL 데이터 저장 및 조회 확인
- 예외 상황(잘못된 요청, 존재하지 않는 데이터 등)에 대한 응답 검증
- 발견된 오류 수정 후 재테스트를 통해 정상 동작 여부 확인

최종적으로 주요 API의 정상 동작과 데이터 저장 여부를 확인하고, 예외 상황에 대한 응답을 검증하여 서비스의 안정성을 점검하였습니다.
