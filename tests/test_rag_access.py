import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.rag import vector_store


PATIENTS = (
    (1, "AURAMED-P-10234", "Amara Patel"),
    (2, "AURAMED-P-10235", "Daniel Okafor"),
    (3, "AURAMED-P-10236", "Maya Chen"),
)


class PatientScopedRetrievalTests(unittest.TestCase):
    def test_query_filters_and_returns_only_each_requested_patient(self) -> None:
        documents = [
            "[Report: CBC] Patient Name: Amara Patel Patient Code: AURAMED-P-10234",
            "[Report: CBC] Patient Name: Daniel Okafor Patient ID: AURAMED-P-10235",
            "[Report: ECG]\nPatient Name\nMaya Chen\nPatient ID\nAURAMED-P-10236",
        ]
        metadatas = [
            {
                "patient_id": patient_id,
                "patient_code": patient_code,
                "report_id": report_id,
                "report_title": "Report",
                "report_date": "2026-10-01",
                "chunk_index": 0,
            }
            for patient_id, patient_code, _ in PATIENTS
            for report_id in [patient_id + 100]
        ]

        with (
            patch.object(
                vector_store.embedding_model,
                "encode",
                return_value=SimpleNamespace(tolist=lambda: [[0.0]]),
            ),
            patch.object(
                vector_store.collection,
                "query",
                return_value={
                    "documents": [documents],
                    "metadatas": [metadatas],
                    "distances": [[0.1, 0.2, 0.3]],
                },
            ) as query,
        ):
            for patient_id, patient_code, patient_name in PATIENTS:
                with self.subTest(patient_id=patient_id):
                    chunks = vector_store.query_chunks(
                        patient_id,
                        patient_code,
                        patient_name,
                        "report",
                        top_k=3,
                    )

                    self.assertTrue(chunks)
                    self.assertTrue(
                        all(chunk["patient_id"] == patient_id for chunk in chunks)
                    )
                    self.assertTrue(
                        all(
                            chunk["patient_code"] == patient_code
                            for chunk in chunks
                        )
                    )
                    self.assertEqual(
                        query.call_args.kwargs["where"],
                        {"patient_id": patient_id},
                    )

    def test_query_drops_report_with_mismatched_document_identity(self) -> None:
        document = (
            "[Report: ECG] Patient Name: Jane Doe "
            "Patient Code: AURAMED-P-10234"
        )
        metadata = {
            "patient_id": 3,
            "patient_code": "AURAMED-P-10236",
            "report_id": 14,
            "report_title": "ECG",
            "report_date": "2026-10-01",
            "chunk_index": 0,
        }
        with (
            patch.object(
                vector_store.embedding_model,
                "encode",
                return_value=SimpleNamespace(tolist=lambda: [[0.0]]),
            ),
            patch.object(
                vector_store.collection,
                "query",
                return_value={
                    "documents": [[document]],
                    "metadatas": [[metadata]],
                    "distances": [[0.1]],
                },
            ),
        ):
            chunks = vector_store.query_chunks(
                3,
                "AURAMED-P-10236",
                "Maya Chen",
                "stroke symptoms",
                top_k=1,
            )

        self.assertEqual(chunks, [])


if __name__ == "__main__":
    unittest.main()
