import json
import unittest

from shared.task_contract import (
    PREDICT_PNEUMONIA_TASK,
    SCHEMA_VERSION,
    PredictionResultMessage,
    PredictionTask,
    TaskValidationError,
)


class PredictionTaskContractTests(unittest.TestCase):
    def test_round_trip_preserves_complete_contract(self) -> None:
        task = PredictionTask.create(
            job_id="a" * 32,
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/test.png",
            ai_model="pneumonia_ensemble_v1",
        )

        restored = PredictionTask.from_json(task.to_json())

        self.assertEqual(restored, task)
        self.assertEqual(restored.schema_version, SCHEMA_VERSION)
        self.assertEqual(restored.task_name, PREDICT_PNEUMONIA_TASK)
        self.assertEqual(restored.attempt, 1)

    def test_missing_field_is_rejected(self) -> None:
        raw = json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "job_id": "job-1",
                "task_name": PREDICT_PNEUMONIA_TASK,
            }
        )

        with self.assertRaises(TaskValidationError):
            PredictionTask.from_json(raw)

    def test_unknown_schema_is_rejected(self) -> None:
        task = PredictionTask.create(
            job_id="job-1",
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/test.png",
            ai_model="pneumonia_ensemble_v1",
        ).to_dict()
        task["schema_version"] = "999"

        with self.assertRaises(TaskValidationError):
            PredictionTask.from_mapping(task)

    def test_unknown_handler_name_is_rejected_by_contract(self) -> None:
        task = PredictionTask.create(
            job_id="job-1",
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/test.png",
            ai_model="pneumonia_ensemble_v1",
        ).to_dict()
        task["task_name"] = "arbitrary_function"

        with self.assertRaises(TaskValidationError):
            PredictionTask.from_mapping(task)

    def test_non_positive_identifiers_are_rejected(self) -> None:
        task = PredictionTask.create(
            job_id="job-1",
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/test.png",
            ai_model="pneumonia_ensemble_v1",
        ).to_dict()
        task["xray_image_id"] = 0

        with self.assertRaises(TaskValidationError):
            PredictionTask.from_mapping(task)

    def test_result_stream_round_trip(self) -> None:
        task = PredictionTask.create(
            job_id="job-1",
            record_id=7,
            xray_image_id=19,
            image_url="/media/xray/test.png",
            ai_model="pneumonia_ensemble_v1",
        )
        result = PredictionResultMessage.create(
            task=task,
            is_pneumonia=True,
            confidence=0.8123,
            queue_wait_seconds=0.1,
            inference_seconds=0.2,
            total_seconds=0.3,
        )

        restored = PredictionResultMessage.from_mapping(
            result.to_stream_fields()
        )

        self.assertEqual(restored, result)


if __name__ == "__main__":
    unittest.main()
