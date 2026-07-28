"""폐렴 추론 작업 메시지 계약.

API와 Worker가 서로 다른 이미지나 모델을 처리하는 일을 막기 위해 메시지
필드와 검증 규칙을 한 모듈에서 공유한다.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any

SCHEMA_VERSION = "1"
PREDICT_PNEUMONIA_TASK = "predict_pneumonia"


class TaskValidationError(ValueError):
    """지원하지 않거나 필수 값이 없는 작업 메시지."""


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class PredictionTask:
    schema_version: str
    job_id: str
    task_name: str
    record_id: int
    xray_image_id: int
    image_url: str
    ai_model: str
    created_at: str
    attempt: int

    @classmethod
    def create(
        cls,
        *,
        job_id: str,
        record_id: int,
        xray_image_id: int,
        image_url: str,
        ai_model: str,
    ) -> PredictionTask:
        return cls(
            schema_version=SCHEMA_VERSION,
            job_id=job_id,
            task_name=PREDICT_PNEUMONIA_TASK,
            record_id=record_id,
            xray_image_id=xray_image_id,
            image_url=image_url,
            ai_model=ai_model,
            created_at=utc_now_iso(),
            attempt=1,
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PredictionTask:
        try:
            task = cls(
                schema_version=str(data["schema_version"]),
                job_id=str(data["job_id"]),
                task_name=str(data["task_name"]),
                record_id=int(data["record_id"]),
                xray_image_id=int(data["xray_image_id"]),
                image_url=str(data["image_url"]),
                ai_model=str(data["ai_model"]),
                created_at=str(data["created_at"]),
                attempt=int(data["attempt"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise TaskValidationError(f"잘못된 작업 메시지: {error}") from error
        task.validate()
        return task

    @classmethod
    def from_json(cls, raw: str | bytes) -> PredictionTask:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as error:
            raise TaskValidationError(f"JSON 파싱 실패: {error}") from error
        if not isinstance(data, dict):
            raise TaskValidationError("작업 메시지는 JSON object여야 합니다.")
        return cls.from_mapping(data)

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise TaskValidationError(
                f"지원하지 않는 schema_version: {self.schema_version}"
            )
        if self.task_name != PREDICT_PNEUMONIA_TASK:
            raise TaskValidationError(f"지원하지 않는 task_name: {self.task_name}")
        if not self.job_id or not self.image_url or not self.ai_model:
            raise TaskValidationError("job_id, image_url, ai_model은 필수입니다.")
        if self.record_id < 1 or self.xray_image_id < 1 or self.attempt < 1:
            raise TaskValidationError(
                "record_id, xray_image_id, attempt는 양수여야 합니다."
            )
        try:
            datetime.fromisoformat(self.created_at)
        except ValueError as error:
            raise TaskValidationError("created_at은 ISO 8601 형식이어야 합니다.") from error

    def to_dict(self) -> dict[str, str | int]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"))

    def to_stream_fields(self) -> dict[str, str]:
        return {key: str(value) for key, value in self.to_dict().items()}

    def with_attempt(self, attempt: int) -> PredictionTask:
        task = replace(self, attempt=attempt)
        task.validate()
        return task


@dataclass(frozen=True, slots=True)
class PredictionResultMessage:
    schema_version: str
    job_id: str
    task_name: str
    record_id: int
    xray_image_id: int
    ai_model: str
    attempt: int
    is_pneumonia: bool
    confidence: float
    queue_wait_seconds: float
    inference_seconds: float
    total_seconds: float
    completed_at: str

    @classmethod
    def create(
        cls,
        *,
        task: PredictionTask,
        is_pneumonia: bool,
        confidence: float,
        queue_wait_seconds: float,
        inference_seconds: float,
        total_seconds: float,
    ) -> PredictionResultMessage:
        return cls(
            schema_version=task.schema_version,
            job_id=task.job_id,
            task_name=task.task_name,
            record_id=task.record_id,
            xray_image_id=task.xray_image_id,
            ai_model=task.ai_model,
            attempt=task.attempt,
            is_pneumonia=is_pneumonia,
            confidence=confidence,
            queue_wait_seconds=queue_wait_seconds,
            inference_seconds=inference_seconds,
            total_seconds=total_seconds,
            completed_at=utc_now_iso(),
        )

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
    ) -> PredictionResultMessage:
        try:
            result = cls(
                schema_version=str(data["schema_version"]),
                job_id=str(data["job_id"]),
                task_name=str(data["task_name"]),
                record_id=int(data["record_id"]),
                xray_image_id=int(data["xray_image_id"]),
                ai_model=str(data["ai_model"]),
                attempt=int(data["attempt"]),
                is_pneumonia=str(data["is_pneumonia"]) in {"1", "true", "True"},
                confidence=float(data["confidence"]),
                queue_wait_seconds=float(data["queue_wait_seconds"]),
                inference_seconds=float(data["inference_seconds"]),
                total_seconds=float(data["total_seconds"]),
                completed_at=str(data["completed_at"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise TaskValidationError(f"잘못된 결과 메시지: {error}") from error
        result.validate()
        return result

    def validate(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise TaskValidationError(
                f"지원하지 않는 schema_version: {self.schema_version}"
            )
        if self.task_name != PREDICT_PNEUMONIA_TASK:
            raise TaskValidationError(f"지원하지 않는 task_name: {self.task_name}")
        if (
            not self.job_id
            or not self.ai_model
            or self.record_id < 1
            or self.xray_image_id < 1
            or self.attempt < 1
        ):
            raise TaskValidationError("결과 메시지의 식별자가 올바르지 않습니다.")
        if not 0.0 <= self.confidence <= 1.0:
            raise TaskValidationError("confidence는 0과 1 사이여야 합니다.")
        try:
            datetime.fromisoformat(self.completed_at)
        except ValueError as error:
            raise TaskValidationError(
                "completed_at은 ISO 8601 형식이어야 합니다."
            ) from error

    def to_stream_fields(self) -> dict[str, str]:
        fields = {key: str(value) for key, value in asdict(self).items()}
        fields["is_pneumonia"] = "1" if self.is_pneumonia else "0"
        return fields
