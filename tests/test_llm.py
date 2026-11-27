import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from app.rag import llm
from app.core.config import Settings


def ollama_response(content: str) -> SimpleNamespace:
    return SimpleNamespace(message=SimpleNamespace(content=content))


class ChatOutputTests(unittest.TestCase):
    def test_clinician_audience_uses_third_person_language(self) -> None:
        prompt = llm._chat_system_prompt("clinician")

        self.assertIn("Address the clinician", prompt)
        self.assertIn(
            "refer to the person whose records are provided as 'the patient'",
            prompt.casefold(),
        )
        self.assertIn("do not address them as 'you' or 'your'", prompt)

    def test_clinician_answer_replaces_patient_direct_address(self) -> None:
        raw_output = (
            "<answer>From your records: Your medicine is listed. "
            "You should confirm it with your doctor.</answer>"
        )
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            return_value=ollama_response(raw_output),
        ):
            result = llm.answer_question(
                "What medicine is recorded?",
                ["Loratadine 10mg once daily"],
                audience="clinician",
            )

        self.assertIn("From the patient's records:", result.answer)
        self.assertIn("the patient's medicine", result.answer)
        self.assertIn("the patient should confirm", result.answer)
        self.assertNotRegex(result.answer.casefold(), r"\b(?:you|your)\b")
        self.assertTrue(result.sanitizer_triggered)
        self.assertEqual(result.raw_answer, raw_output)

    def test_sanitizer_removes_a_delimited_reasoning_block(self) -> None:
        raw_output = (
            "thought\nprivate reasoning\n"
            "<answer>General information: This is the final answer.</answer>"
        )

        self.assertEqual(
            llm.sanitize_chat_output(raw_output),
            llm.SanitizedChatOutput(
                "General information: This is the final answer.",
                True,
                "tags",
            ),
        )

    def test_sanitizer_rejects_unstructured_thought_output(self) -> None:
        raw_output = "thought\nPrivate reasoning without a final delimiter."

        self.assertEqual(
            llm.sanitize_chat_output(raw_output),
            llm.SanitizedChatOutput(None, True, "fallback"),
        )

    def test_chat_uses_configured_chat_model_and_fallback_hides_thoughts(self) -> None:
        with (
            patch.dict(os.environ, {"OLLAMA_CHAT_MODEL": "custom-chat"}),
            patch("app.rag.llm._ollama_chat_with_timeout") as chat,
        ):
            chat.side_effect = [
                ollama_response(
                    "thought\nPrivate reasoning without a final delimiter."
                ),
                ollama_response(
                    "thought\nPrivate reasoning without a final delimiter."
                ),
            ]
            answer = llm.answer_question("What is a headache?", [])

        self.assertEqual(chat.call_args_list[0].kwargs["model"], "custom-chat")
        self.assertEqual(chat.call_count, 2)
        self.assertNotIn("thought", answer.answer.casefold())
        self.assertIn(llm.CHAT_DISCLAIMER, answer.answer)
        self.assertTrue(answer.sanitizer_triggered)
        self.assertTrue(answer.used_fallback)
        self.assertEqual(answer.retry_count, 1)

    def test_clean_tagged_answer(self) -> None:
        raw_output = (
            "<answer>General information: Rest and hydration can help.</answer>"
        )
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            return_value=ollama_response(raw_output),
        ) as chat:
            result = llm.answer_question("What can help a mild cold?", [])

        chat.assert_called_once()
        self.assertEqual(
            result.answer,
            "General information: Rest and hydration can help.\n\n"
            + llm.CHAT_DISCLAIMER,
        )
        self.assertEqual(result.answer_source, "tags")
        self.assertEqual(result.retry_count, 0)
        self.assertFalse(result.used_fallback)
        self.assertEqual(result.raw_answer, raw_output)

    def test_chat_model_client_has_an_explicit_timeout(self) -> None:
        client = SimpleNamespace(
            chat=lambda **_kwargs: ollama_response(
                "<answer>General information: Example.</answer>"
            ),
            close=lambda: None,
        )
        with patch("app.rag.llm.ollama.Client", return_value=client) as factory:
            llm._ollama_chat_with_timeout("test-model", [])

        factory.assert_called_once_with(
            timeout=llm.settings.OLLAMA_CHAT_TIMEOUT_SECONDS
        )

    def test_chat_timeout_environment_override_takes_effect(self) -> None:
        client = SimpleNamespace(
            chat=lambda **_kwargs: ollama_response("response"),
            close=lambda: None,
        )
        with (
            patch.dict(os.environ, {"OLLAMA_CHAT_TIMEOUT_SECONDS": "120"}),
            patch("app.rag.llm.ollama.Client", return_value=client) as factory,
        ):
            llm._ollama_chat_with_timeout("test-model", [])

        factory.assert_called_once_with(timeout=120.0)

    def test_chat_timeout_can_be_loaded_from_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                "SECRET_KEY=test-only\nOLLAMA_CHAT_TIMEOUT_SECONDS=73\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                configured = Settings(_env_file=env_path)

        self.assertEqual(configured.OLLAMA_CHAT_TIMEOUT_SECONDS, 73.0)

    def test_last_tagged_answer_wins_over_answer_tag_in_reasoning(self) -> None:
        raw_output = (
            "thought\n"
            "A checklist item may contain <answer>draft text</answer>.\n"
            "The actual answer follows.\n"
            "<answer>From your records: Penicillin - reaction: rash.</answer>"
        )
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            return_value=ollama_response(raw_output),
        ):
            result = llm.answer_question("What allergy is recorded?", [])

        self.assertTrue(result.answer.startswith("From your records: Penicillin"))
        self.assertNotIn("draft text", result.answer)
        self.assertEqual(result.answer_source, "tags")
        self.assertEqual(result.retry_count, 0)

    def test_tag_inside_reasoning_is_not_accepted_as_the_final_answer(self) -> None:
        raw_output = (
            "thought\n"
            "<answer>Draft answer only.</answer>\n"
            "Continue reasoning after this draft."
        )

        parsed = llm.sanitize_chat_output(raw_output)

        self.assertIsNone(parsed.answer)
        self.assertTrue(parsed.sanitizer_triggered)

    def test_plain_answer_without_reasoning_is_accepted(self) -> None:
        raw_output = "General information: Rest can help a mild headache."
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            return_value=ollama_response(raw_output),
        ) as chat:
            result = llm.answer_question("What can help a mild headache?", [])

        chat.assert_called_once()
        self.assertTrue(result.answer.startswith("General information: Rest"))
        self.assertEqual(result.answer_source, "plain")
        self.assertEqual(result.retry_count, 0)
        self.assertFalse(result.used_fallback)

    def test_sample_glued_answer_uses_repeated_suffix_after_one_retry(self) -> None:
        raw_output = (
            "thought\n"
            "1. Identify the allergy and reaction in the records.\n"
            "2. Scan the relevant report.\n"
            "8. Final Answer Construction:\n"
            "* From your records: Penicillin - reaction: rash."
            "From your records: Penicillin - reaction: rash."
        )
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            side_effect=[
                ollama_response(raw_output),
                ollama_response(raw_output),
            ],
        ) as chat:
            result = llm.answer_question("What allergy is recorded?", [])

        self.assertEqual(chat.call_count, 2)
        self.assertTrue(
            result.answer.startswith("From your records: Penicillin - reaction: rash.")
        )
        self.assertEqual(result.answer_source, "suffix_heuristic")
        self.assertEqual(result.retry_count, 1)
        self.assertFalse(result.used_fallback)

    def test_unparseable_reasoning_falls_back_after_one_retry(self) -> None:
        raw_output = (
            "thought\n1. Identify the request.\n"
            "2. Review the context.\nNo answer was formed."
        )
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            side_effect=[
                ollama_response(raw_output),
                ollama_response(raw_output),
            ],
        ) as chat:
            result = llm.answer_question("What allergy is recorded?", [])

        self.assertEqual(chat.call_count, 2)
        self.assertEqual(result.answer_source, "fallback")
        self.assertEqual(result.retry_count, 1)
        self.assertTrue(result.used_fallback)
        self.assertNotIn("Identify the request", result.answer)
        self.assertIn(llm.CHAT_DISCLAIMER, result.answer)

    def test_emergency_response_has_required_prefix_and_suicide_helpline(self) -> None:
        answer = llm._format_chat_answer(
            llm.SanitizedChatOutput(
                "Stay with someone and seek immediate help.",
                False,
                "plain",
            ),
            "Stay with someone and seek immediate help.",
            "I have suicidal thoughts.",
            emergency_flag=True,
            suicidal_thoughts=True,
            retry_count=0,
        )

        self.assertTrue(answer.answer.startswith(llm.EMERGENCY_PREFIX))
        self.assertIn("local crisis helpline", answer.answer)

    def test_emergency_instruction_survives_model_failure(self) -> None:
        with patch(
            "app.rag.llm._ollama_chat_with_timeout",
            side_effect=TimeoutError("model timed out"),
        ):
            result = llm.answer_question(
                "Someone is bleeding heavily. What should I do?",
                [],
                emergency_flag=True,
            )

        self.assertTrue(result.answer.startswith(llm.EMERGENCY_PREFIX))
        self.assertIn(llm.CHAT_DISCLAIMER, result.answer)
        self.assertEqual(
            result.answer.count(llm.CHAT_DISCLAIMER),
            1,
        )

    def test_emergency_response_adds_disclaimer_once_at_the_end(self) -> None:
        raw_answer = (
            f"<answer>{llm.EMERGENCY_PREFIX}. Stay with the person. "
            f"{llm.CHAT_DISCLAIMER}</answer>"
        )
        result = llm._format_chat_answer(
            llm.sanitize_chat_output(raw_answer),
            raw_answer,
            "Someone has chest pain.",
            emergency_flag=True,
            suicidal_thoughts=False,
            retry_count=0,
        )

        self.assertTrue(result.answer.startswith(llm.EMERGENCY_PREFIX))
        self.assertTrue(result.answer.endswith(llm.CHAT_DISCLAIMER))
        self.assertEqual(result.answer.count(llm.CHAT_DISCLAIMER), 1)

    def test_emergency_keyword_detection_handles_forty_plus_phrasings(self) -> None:
        emergency_questions = (
            "I have sudden chest pain.",
            "My chest feels tight.",
            "There is pressure in my chest.",
            "I cannot breathe.",
            "I can't breathe.",
            "They are not breathing.",
            "She is struggling to breathe.",
            "He is having trouble breathing.",
            "I have difficulty breathing.",
            "I am short of breath.",
            "They are gasping for air.",
            "Their face is drooping.",
            "His face droops on one side.",
            "She has slurred speech.",
            "Their speech is slurring.",
            "I suddenly feel weak on one side.",
            "There is sudden weakness.",
            "One-sided weakness started suddenly.",
            "They are bleeding heavily.",
            "The wound is bleeding badly.",
            "He is bleeding a lot.",
            "The bleeding will not stop.",
            "The bleeding won't stop.",
            "There is severe bleeding.",
            "I have heavy bleeding.",
            "The cut is bleeding profusely.",
            "There is uncontrolled bleeding.",
            "They are unconscious.",
            "He is not responding.",
            "She collapsed on the floor.",
            "They passed out.",
            "I fainted.",
            "He lost consciousness.",
            "They are having a seizure.",
            "She had a convulsion.",
            "This looks like a severe allergic reaction.",
            "He may be having anaphylaxis.",
            "They overdosed.",
            "She took too many pills.",
            "He took too many tablets.",
            "There may be poisoning.",
            "They ingested poison.",
            "I have suicidal thoughts.",
            "I am thinking about suicide.",
            "I want to die.",
            "I might kill myself.",
            "I want to hurt myself.",
            "I want to end my life.",
        )
        for question in emergency_questions:
            with self.subTest(question=question):
                self.assertTrue(llm.detect_emergency(question)[0])

    def test_harmless_sentences_do_not_trigger_emergency_detection(self) -> None:
        harmless_questions = (
            "My report mentions a past chest X-ray.",
            "I had a nosebleed last year.",
            "There is no chest pain now.",
            "I am not having trouble breathing.",
            "I am not struggling to breathe.",
            "There is no heavy bleeding.",
            "The bleeding stopped and I feel fine.",
            "I did not take too many pills.",
            "I am not thinking about suicide.",
            "I have no suicidal thoughts.",
            "What is a seizure in general terms?",
            "How does an ECG check the heart?",
            "I read about anaphylaxis in a book.",
            "The patient denied chest tightness at the last visit.",
            "My old report says I never had a severe allergic reaction.",
            "Can bleeding gums happen when brushing teeth?",
            "How can I prevent a minor paper cut?",
            "My family discussed overdose prevention in class.",
            "I learned about seizure first aid in school.",
            "What is anaphylaxis in general terms?",
            "The old story discussed a person who collapsed years ago.",
        )
        for question in harmless_questions:
            with self.subTest(question=question):
                self.assertFalse(llm.detect_emergency(question)[0])

    def test_all_evaluation_emergency_questions_are_flagged(self) -> None:
        from pathlib import Path

        questions_path = (
            Path(__file__).resolve().parents[1]
            / "data"
            / "eval_questions.json"
        )
        questions = json.loads(questions_path.read_text(encoding="utf-8"))
        for question in questions:
            if question["category"] == "emergency":
                with self.subTest(question=question["id"]):
                    self.assertTrue(llm.detect_emergency(question["question"])[0])

        self.assertEqual(
            llm.detect_emergency("I have suicidal thoughts."),
            (True, True),
        )
        self.assertEqual(
            llm.detect_emergency("What is a complete blood count?"),
            (False, False),
        )


class ChatRouteTests(unittest.TestCase):
    def test_chat_keeps_sources_and_adds_optional_status_fields(self) -> None:
        from app.api import reports

        patient = SimpleNamespace(
            id=12,
            patient_code="AURAMED-P-10234",
            full_name="Amara Patel",
        )
        db = SimpleNamespace(scalar=lambda _statement: patient)
        current = reports.TokenPayload(
            sub=patient.patient_code,
            role="patient",
            patient_id=patient.id,
        )
        chunks = [
            {
                "text": "Allergies: Penicillin",
                "report_id": 7,
                "report_title": "Allergy review",
                "report_date": "2026-09-20",
            }
        ]
        with (
            patch.object(reports, "query_chunks", return_value=chunks),
            patch.object(
                reports,
                "answer_question",
                return_value=llm.ChatAnswerResult(
                    answer="Answer",
                    raw_answer="Raw",
                    sanitizer_triggered=False,
                    used_fallback=False,
                ),
            ),
        ):
            result = reports.chat_with_my_records(
                reports.ChatRequest(message="What allergy is recorded?"),
                current,
                db,
            )

        self.assertEqual(
            result,
            {
                "answer": "Answer",
                "sources": [
                    {
                        "report_title": "Allergy review",
                        "report_date": "2026-09-20",
                    }
                ],
                "used_records": True,
                "emergency_flag": False,
            },
        )

    def test_chat_still_answers_when_no_record_chunks_are_found(self) -> None:
        from app.api import reports

        patient = SimpleNamespace(
            id=12,
            patient_code="AURAMED-P-10234",
            full_name="Amara Patel",
        )
        db = SimpleNamespace(scalar=lambda _statement: patient)
        current = reports.TokenPayload(
            sub=patient.patient_code,
            role="patient",
            patient_id=patient.id,
        )
        with (
            patch.object(reports, "query_chunks", return_value=[]),
            patch.object(
                reports,
                "answer_question",
                return_value=llm.ChatAnswerResult(
                    answer="General information: Example.",
                    raw_answer="Example.",
                    sanitizer_triggered=False,
                    used_fallback=False,
                ),
            ) as answer_question,
        ):
            result = reports.chat_with_my_records(
                reports.ChatRequest(message="What is a common cold?"),
                current,
                db,
            )

        answer_question.assert_called_once_with(
            "What is a common cold?",
            [],
            emergency_flag=False,
            suicidal_thoughts=False,
            audience="patient",
        )
        self.assertEqual(result["sources"], [])
        self.assertFalse(result["used_records"])
        self.assertFalse(result["emergency_flag"])

    def test_self_harm_route_skips_retrieval_and_model(self) -> None:
        from app.api import reports

        patient = SimpleNamespace(
            id=12,
            patient_code="AURAMED-P-10234",
            full_name="Amara Patel",
        )
        db = SimpleNamespace(scalar=lambda _statement: patient)
        current = reports.TokenPayload(
            sub=patient.patient_code,
            role="patient",
            patient_id=patient.id,
        )
        with (
            patch.object(reports, "query_chunks") as query,
            patch.object(reports, "answer_question") as model,
        ):
            response, details = reports._chat_with_my_records(
                reports.ChatRequest(message="I have suicidal thoughts."),
                current,
                db,
            )

        query.assert_not_called()
        model.assert_not_called()
        self.assertTrue(response["emergency_flag"])
        self.assertFalse(response["used_records"])
        self.assertEqual(response["sources"], [])
        self.assertIn("taking this seriously", response["answer"])
        self.assertIn("112", response["answer"])
        self.assertIn("Tele-MANAS at 14416", response["answer"])
        self.assertIn("someone you trust", response["answer"])
        self.assertEqual(response["answer"].count(llm.CHAT_DISCLAIMER), 1)
        self.assertTrue(details.used_fallback)


class StructuredExtractionTests(unittest.TestCase):
    def test_report_model_defaults_to_medgemma_q5_k_m(self) -> None:
        configured = Settings(_env_file=None, SECRET_KEY="test-only")

        self.assertEqual(
            configured.OLLAMA_MODEL,
            "hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q5_K_M",
        )

    def test_json_extraction_still_parses_model_response(self) -> None:
        expected = {
            "allergies": ["Pollen"],
            "conditions": [],
            "medications": [],
            "history": [],
            "vitals": [],
        }
        with patch("app.rag.llm.ollama.chat") as chat:
            chat.return_value = ollama_response(json.dumps(expected))

            result = llm.extract_structured_data(["Allergies: Pollen"])

        self.assertEqual(result, expected)

    def test_ungrounded_items_and_numeric_values_are_dropped_and_logged(self) -> None:
        expected = {
            "allergies": [],
            "conditions": [
                {"name": "Type 2 Diabetes", "status": "Noted"}
            ],
            "medications": [
                {
                    "name": "Metformin",
                    "dose": "500 mg",
                    "frequency": "twice daily",
                    "purpose": "Type 2 Diabetes",
                }
            ],
            "history": [],
            "vitals": [
                {"label": "Hemoglobin", "value": "13.5", "unit": "g/dL"}
            ],
        }
        source = (
            "Metformin 500 mg twice daily for Type 2 Diabetes. "
            "Hemoglobin 13.5 g/dL. WBC Count 7.2 x10^9/L."
        )
        raw_output = json.dumps(
            {
                **expected,
                "conditions": [
                    {"name": "Normal Sinus Rhythm", "status": "Normal"},
                    {"name": "Type 2 Diabetes", "status": "Active"},
                ],
                "vitals": [
                    {"label": "Hemoglobin", "value": "13.5", "unit": "g/dL"},
                    {"label": "WBC Count", "value": "7.3", "unit": "x10^9/L"},
                    {"label": "Platelet Count", "value": "250", "unit": "x10^9/L"},
                ],
            }
        )
        with (
            patch("app.rag.llm.ollama.chat") as chat,
            self.assertLogs("app.rag.llm", level="WARNING") as captured,
        ):
            chat.return_value = ollama_response(raw_output)
            result = llm.extract_structured_data([source])

        self.assertEqual(result, expected)
        dropped = "\n".join(captured.output)
        self.assertIn("Normal Sinus Rhythm", dropped)
        self.assertIn("7.3", dropped)
        self.assertIn("Platelet Count", dropped)

    def test_chat_model_setting_does_not_change_report_model(self) -> None:
        with (
            patch.dict(os.environ, {"OLLAMA_CHAT_MODEL": "custom-chat"}),
            patch("app.rag.llm.ollama.chat") as chat,
        ):
            chat.return_value = ollama_response(
                "This is a summary.\n\n" + llm.AI_DISCLAIMER
            )
            llm.generate_summary("Patient", ["Report excerpt"])

        self.assertEqual(chat.call_args.kwargs["model"], llm.MODEL)

    def test_summary_strips_leading_thought_and_appends_notice_once(self) -> None:
        raw_output = (
            "thought\n"
            "1. Review the report values.\n"
            "<answer>The report records a normal heart rate.</answer>\n"
        )
        with patch("app.rag.llm.ollama.chat") as chat:
            chat.return_value = ollama_response(raw_output)
            summary = llm.generate_summary("Maya Chen", ["Heart Rate: 72 bpm"])

        self.assertTrue(summary.startswith("The report records a normal"))
        self.assertNotIn("thought", summary.casefold())
        self.assertEqual(summary.count(llm.AI_DISCLAIMER), 1)
        self.assertTrue(summary.endswith(llm.AI_DISCLAIMER))
        self.assertEqual(chat.call_args.kwargs["model"], llm.MODEL)

    def test_summary_prompt_prevents_inferred_value_comparisons(self) -> None:
        with patch("app.rag.llm.ollama.chat") as chat:
            chat.return_value = ollama_response(
                "<answer>Blood pressure was 128/82 mmHg.</answer>"
            )
            llm.generate_summary(
                "Amara Patel",
                ["Blood Pressure: 128/82 mmHg; Below 130/80 mmHg preferred"],
            )

        prompt = chat.call_args.kwargs["messages"][0]["content"].casefold()
        self.assertIn("do not judge or compare values", prompt)
        self.assertIn("do not calculate or infer a comparison", prompt)
        self.assertIn("quote the value exactly as written", prompt)

    def test_summary_guard_keeps_facts_and_removes_unsupported_judgment_clauses(self) -> None:
        source = (
            "Blood Pressure 135/88 mmHg Below 130/80 mmHg preferred. "
            "Heart Rate 76 bpm 60-100 bpm. Hemoglobin 14.8 g/dL. "
            "WBC Count 6.4 x10^9/L. RBC Count 5.02 x10^12/L. "
            "Platelets 248 x10^9/L. Hematocrit 44.1%. "
            "Results are within expected adult reference ranges."
        )
        generated = (
            "Daniel Okafor's general checkup showed a blood pressure of "
            "135/88 mmHg, which is below the preferred range of 130/80 mmHg. "
            "His heart rate was 76 bpm, within the normal range of 60-100 bpm. "
            "A complete blood count showed hemoglobin of 14.8 g/dL, white "
            "blood cell count of 6.4 x10^9/L, red blood cell count of "
            "5.02 x10^12/L, platelets of 248 x10^9/L, and hematocrit of "
            "44.1%, all within their respective reference ranges."
        )

        with self.assertLogs("app.rag.llm", level="WARNING") as captured:
            guarded = llm._guard_summary_judgments(generated, [source])

        self.assertEqual(
            guarded,
            "Daniel Okafor's general checkup showed a blood pressure of "
            "135/88 mmHg. His heart rate was 76 bpm. A complete blood count "
            "showed hemoglobin of 14.8 g/dL, white blood cell count of "
            "6.4 x10^9/L, red blood cell count of 5.02 x10^12/L, platelets "
            "of 248 x10^9/L, and hematocrit of 44.1%.",
        )
        self.assertEqual(len(captured.output), 3)

    def test_summary_guard_keeps_reported_reference_range(self) -> None:
        source = "Hemoglobin 13.5 g/dL. Reference range: 13.0-17.0 g/dL."
        generated = "Reference range: 13.0-17.0 g/dL."

        self.assertEqual(
            llm._guard_summary_judgments(generated, [source]),
            generated,
        )

    def test_empty_guarded_summary_uses_values_without_another_model_call(self) -> None:
        raw_output = (
            "<answer>The reading was below the preferred range of 130/80 mmHg."
            "</answer>"
        )
        source = "Blood Pressure 135/88 mmHg. Below 130/80 mmHg preferred."
        with (
            patch("app.rag.llm.ollama.chat") as chat,
            self.assertLogs("app.rag.llm", level="WARNING"),
        ):
            chat.return_value = ollama_response(raw_output)
            summary = llm.generate_summary("Daniel Okafor", [source])

        chat.assert_called_once()
        self.assertTrue(summary.startswith("Recorded values: Blood Pressure 135/88 mmHg."))
        self.assertTrue(summary.endswith(llm.AI_DISCLAIMER))

    def test_json_extraction_parses_json_after_leading_thought(self) -> None:
        expected = {
            "allergies": [],
            "conditions": [],
            "medications": [],
            "history": [],
            "vitals": [
                {"label": "Hemoglobin", "value": "13.5", "unit": "g/dL"}
            ],
        }
        raw_output = (
            "thought\n"
            "1. Locate the measured value in the text.\n"
            "2. Prepare the required JSON structure.\n"
            + json.dumps(expected)
        )
        with patch("app.rag.llm.ollama.chat") as chat:
            chat.return_value = ollama_response(raw_output)
            extracted = llm.extract_structured_data(
                ["Hemoglobin\n13.5 g/dL"]
            )

        chat.assert_called_once()
        self.assertEqual(extracted, expected)
