import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import reports
from app.core.config import settings
from app.db.session import Base
from app.models import AuditLog, Hospital, MedicalReport, Patient, ReportType


class HospitalPatientRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self.session_factory = sessionmaker(bind=engine)
        self.db = self.session_factory()
        self.hospital = Hospital(name="Test Hospital", hashed_key="not-used")
        self.other_hospital = Hospital(name="Another Hospital", hashed_key="unused")
        self.patient = Patient(
            patient_code="AURAMED-P-10235",
            full_name="Daniel Okafor",
            phone_number="000",
        )
        self.other_patient = Patient(
            patient_code="AURAMED-P-10234",
            full_name="Amara Patel",
            phone_number="001",
        )
        self.db.add_all(
            [self.hospital, self.other_hospital, self.patient, self.other_patient]
        )
        self.db.flush()
        self.patient_report = MedicalReport(
            patient_id=self.patient.id,
            hospital_id=self.hospital.id,
            report_type=ReportType.BLOOD,
            title="Complete Blood Count",
            file_path="reports/cbc.pdf",
            created_at=datetime(2026, 9, 15, tzinfo=timezone.utc),
        )
        self.other_report = MedicalReport(
            patient_id=self.other_patient.id,
            hospital_id=self.other_hospital.id,
            report_type=ReportType.OTHER,
            title="Other patient report",
            file_path="reports/other.pdf",
            created_at=datetime(2026, 9, 20, tzinfo=timezone.utc),
        )
        self.db.add_all([self.patient_report, self.other_report])
        self.db.commit()

        self.app = FastAPI()
        self.app.include_router(reports.router)

        def override_db():
            yield self.db

        self.app.dependency_overrides[reports.get_db] = override_db
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.app.dependency_overrides.clear()
        self.db.close()

    @staticmethod
    def _token(role: str, patient_id: int | None = None, hospital_id: int | None = None) -> str:
        return jwt.encode(
            {
                "sub": "Test Hospital" if role == "hospital" else "AURAMED-P-10235",
                "role": role,
                "patient_id": patient_id,
                "hospital_id": hospital_id,
            },
            settings.SECRET_KEY,
            algorithm="HS256",
        )

    def _headers(self, role: str = "hospital") -> dict[str, str]:
        token = self._token(
            role,
            patient_id=self.patient.id if role == "patient" else None,
            hospital_id=self.hospital.id if role == "hospital" else None,
        )
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def _paths(patient_code: str = "AURAMED-P-10235") -> list[tuple[str, dict | None]]:
        base = f"/hospitals/patients/{patient_code}"
        return [
            (f"{base}/reports", None),
            (f"{base}/summary", None),
            (f"{base}/extracted-data", None),
            (f"{base}/chat", {"message": "What is in this patient's records?"}),
        ]

    def test_hospital_token_reads_all_four_patient_endpoints_and_audits(self) -> None:
        chunk = {
            "text": "Hemoglobin 14.8 g/dL",
            "patient_id": self.patient.id,
            "report_id": self.patient_report.id,
            "report_title": self.patient_report.title,
            "report_date": "2026-09-15",
        }
        with (
            patch.object(reports, "query_chunks", return_value=[chunk]) as retrieval,
            patch.object(
                reports,
                "generate_summary",
                return_value="Summary for the patient.",
            ),
            patch.object(
                reports,
                "extract_structured_data",
                return_value={
                    "allergies": [],
                    "conditions": [],
                    "medications": [],
                    "history": [],
                    "vitals": [
                        {"label": "Hemoglobin", "value": "14.8", "unit": "g/dL"}
                    ],
                },
            ),
            patch.object(
                reports,
                "answer_question",
                return_value=reports.ChatAnswerResult(
                    answer="From your records: Hemoglobin is 14.8 g/dL.",
                    raw_answer="",
                    sanitizer_triggered=False,
                    used_fallback=False,
                ),
            ) as answer_question,
        ):
            responses = []
            for path, body in self._paths():
                response = (
                    self.client.post(path, json=body, headers=self._headers())
                    if body is not None
                    else self.client.get(path, headers=self._headers())
                )
                self.assertEqual(response.status_code, 200, response.text)
                responses.append(response.json())

        self.assertEqual(
            responses[0],
            [
                {
                    "id": self.patient_report.id,
                    "report_type": "BLOOD",
                    "title": "Complete Blood Count",
                    "created_at": "2026-09-15T00:00:00",
                }
            ],
        )
        self.assertEqual(
            responses[1],
            {"summary": "Summary for the patient.", "based_on_reports": 1},
        )
        self.assertEqual(responses[2]["ai_extracted"], True)
        self.assertEqual(responses[2]["data"]["vitals"][0]["value"], "14.8")
        self.assertEqual(responses[3]["sources"][0]["report_title"], "Complete Blood Count")
        answer_question.assert_called_once_with(
            "What is in this patient's records?",
            ["Hemoglobin 14.8 g/dL"],
            emergency_flag=False,
            suicidal_thoughts=False,
            audience="clinician",
        )
        self.assertEqual(retrieval.call_count, 3)
        self.assertTrue(
            all(call.args[0] == self.patient.id for call in retrieval.call_args_list)
        )
        self.assertTrue(
            all(
                call.args[1] == self.patient.patient_code
                for call in retrieval.call_args_list
            )
        )
        audit_rows = self.db.scalars(
            select(AuditLog).where(AuditLog.actor_type == "hospital")
        ).all()
        self.assertEqual(len(audit_rows), 4)
        self.assertTrue(
            all(row.actor_id == "Test Hospital" for row in audit_rows)
        )
        self.assertTrue(
            all(row.target_patient_id == self.patient.id for row in audit_rows)
        )
        self.assertCountEqual(
            [row.action for row in audit_rows],
            [
                "hospital_patient_reports:AURAMED-P-10235",
                "hospital_patient_summary:AURAMED-P-10235",
                "hospital_patient_extracted_data:AURAMED-P-10235",
                "hospital_patient_chat:AURAMED-P-10235",
            ],
        )

    def test_patient_token_is_rejected_from_each_hospital_endpoint(self) -> None:
        for path, body in self._paths():
            with self.subTest(path=path):
                response = (
                    self.client.post(path, json=body, headers=self._headers("patient"))
                    if body is not None
                    else self.client.get(path, headers=self._headers("patient"))
                )
                self.assertEqual(response.status_code, 403)

    def test_missing_token_is_rejected_from_each_hospital_endpoint(self) -> None:
        for path, body in self._paths():
            with self.subTest(path=path):
                response = (
                    self.client.post(path, json=body)
                    if body is not None
                    else self.client.get(path)
                )
                self.assertEqual(response.status_code, 401)

    def test_unknown_patient_code_is_404_for_each_hospital_endpoint(self) -> None:
        for path, body in self._paths("AURAMED-P-99999"):
            with self.subTest(path=path):
                response = (
                    self.client.post(path, json=body, headers=self._headers())
                    if body is not None
                    else self.client.get(path, headers=self._headers())
                )
                self.assertEqual(response.status_code, 404)

    def test_hospital_report_viewer_accepts_hospital_token(self) -> None:
        allowed = self.client.get(
            f"/reports/{self.patient_report.id}",
            headers=self._headers(),
        )
        other_hospital_report = self.client.get(
            f"/reports/{self.other_report.id}",
            headers=self._headers(),
        )

        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(other_hospital_report.status_code, 200)


if __name__ == "__main__":
    unittest.main()
