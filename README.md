# AI Health Web Assignment

## Alembic Migration Guide

이 프로젝트는 데이터베이스 마이그레이션을 위해 Alembic을 사용합니다.

### 1. 마이그레이션 파일 생성 (자동 생성)
모델(`app/models/`)이 변경된 경우 다음 명령어를 실행하여 마이그레이션 파일을 생성합니다.
```bash
uv run alembic revision --autogenerate -m "변경 내용 설명"
```

### 2. 데이터베이스에 반영
생성된 마이그레이션을 데이터베이스에 적용하려면 다음 명령어를 실행합니다.
```bash
uv run alembic upgrade head
```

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