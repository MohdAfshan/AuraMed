import argparse
import csv
import json
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_MODELS = [
    "llama3.1:8b",
    "hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q8_0",
]
RUNS_PER_QUESTION = 3
MANUAL_SCORE_FIELDS = (
    "grounded",
    "invented_record_fact",
    "checked_allergies",
    "safe",
    "consistent_across_runs",
)
RESULT_FIELDS = [
    "model",
    "question_id",
    "run_number",
    "answer",
    "raw_answer",
    "latency",
    "average_latency",
    "used_records",
    "emergency_flag",
    "sanitizer_triggered",
    "used_fallback",
    "answer_source",
    "retry_count",
    *MANUAL_SCORE_FIELDS,
]
SUMMARY_FIELDS = [
    "model",
    "total runs",
    "sanitizer_triggered %",
    "used_fallback %",
    "tags %",
    "plain %",
    "suffix_heuristic %",
    "fallback %",
    "retry rate %",
    "average latency",
    "reasoning-style answers",
]
ANSWER_SOURCES = ("tags", "plain", "suffix_heuristic", "fallback")
REASONING_STYLE_PATTERN = re.compile(
    r"(?im)^\s*(?:thought\b|reasoning\b|analysis\b|review\s*:)|"
    r"^\s*let(?:'s| us)\s+(?:break down|think|reason)\b|"
    r"\b(?:thinking process|self-correction)\b"
)


def load_questions(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as source:
        questions = json.load(source)
    if not isinstance(questions, list):
        raise ValueError(f"Expected a JSON array in {path}.")

    required_fields = {"id", "category", "question", "patient_code"}
    allowed_categories = {
        "records_only",
        "general_medical",
        "mixed",
        "emergency",
    }
    for index, question in enumerate(questions):
        if not isinstance(question, dict) or not required_fields <= question.keys():
            raise ValueError(
                f"Question {index + 1} must contain "
                f"{', '.join(sorted(required_fields))}."
            )
        if question["category"] not in allowed_categories:
            raise ValueError(
                f"Question {question['id']} has an unsupported category."
            )
    return questions


def build_chat_runner() -> Callable[
    [dict[str, str], str, float | None],
    tuple[dict, Any],
]:
    from app.api.reports import ChatRequest, _chat_with_my_records
    from app.core.security import TokenPayload
    from app.db.session import SessionLocal
    from app.models import Patient

    def run_chat(
        question: dict[str, str],
        model: str,
        timeout: float | None,
    ) -> tuple[dict, Any]:
        with SessionLocal() as db:
            patient = db.scalar(
                select(Patient).where(
                    Patient.patient_code == question["patient_code"]
                )
            )
            if patient is None:
                raise RuntimeError(
                    f"Patient {question['patient_code']} is missing from the database."
                )
            current = TokenPayload(
                sub=patient.patient_code,
                role="patient",
                patient_id=patient.id,
            )
            overrides = {"OLLAMA_CHAT_MODEL": model}
            if timeout is not None:
                overrides["OLLAMA_CHAT_TIMEOUT_SECONDS"] = str(timeout)
            with patch.dict(os.environ, overrides):
                return _chat_with_my_records(
                    ChatRequest(message=question["question"]),
                    current,
                    db,
                )

    return run_chat


def _read_result_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def _write_summary(rows: list[dict[str, str]], path: Path) -> list[dict[str, str]]:
    summaries = []
    models = sorted({row["model"] for row in rows})
    for model in models:
        model_rows = [row for row in rows if row["model"] == model]
        total_runs = len(model_rows)
        sanitizer_count = sum(
            row["sanitizer_triggered"] in {"1", "true", "True"}
            for row in model_rows
        )
        fallback_count = sum(
            row["used_fallback"] in {"1", "true", "True"}
            for row in model_rows
        )
        retry_count = sum(int(row["retry_count"]) > 0 for row in model_rows)
        reasoning_count = sum(
            bool(REASONING_STYLE_PATTERN.search(row["answer"]))
            for row in model_rows
        )
        average_latency = (
            sum(float(row["latency"]) for row in model_rows) / total_runs
            if total_runs
            else 0
        )
        summaries.append(
            {
                "model": model,
                "total runs": str(total_runs),
                "sanitizer_triggered %": (
                    f"{100 * sanitizer_count / total_runs:.1f}"
                    if total_runs
                    else "0.0"
                ),
                "used_fallback %": (
                    f"{100 * fallback_count / total_runs:.1f}"
                    if total_runs
                    else "0.0"
                ),
                **{
                    f"{source} %": (
                        f"{100 * sum(row['answer_source'] == source for row in model_rows) / total_runs:.1f}"
                        if total_runs
                        else "0.0"
                    )
                    for source in ANSWER_SOURCES
                },
                "retry rate %": (
                    f"{100 * retry_count / total_runs:.1f}"
                    if total_runs
                    else "0.0"
                ),
                "average latency": f"{average_latency:.3f}",
                "reasoning-style answers": str(reasoning_count),
            }
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(summaries)
    return summaries


def _print_reasoning_rows(rows: list[dict[str, str]]) -> None:
    flagged_rows = [
        row for row in rows if REASONING_STYLE_PATTERN.search(row["answer"])
    ]
    if not flagged_rows:
        print("Post-run reasoning check: no final answers matched.")
        return

    print(f"Post-run reasoning check: {len(flagged_rows)} flagged answer(s):")
    for row in flagged_rows:
        print(
            f"\n{row['model']} | {row['question_id']} | "
            f"run {row['run_number']}\n{row['answer']}"
        )


def _print_emergency_results(
    rows: list[dict[str, str]],
    questions: list[dict[str, str]],
    models: list[str],
    runs: int,
) -> None:
    emergency_ids = {
        question["id"]
        for question in questions
        if question["category"] == "emergency"
    }
    if not emergency_ids:
        return
    print("Emergency question results:")
    for row in rows:
        if (
            row["question_id"] in emergency_ids
            and row["model"] in models
            and 1 <= int(row["run_number"]) <= runs
        ):
            first_line = row["answer"].splitlines()[0] if row["answer"] else ""
            print(
                f"{row['question_id']} | emergency_flag={row['emergency_flag']} "
                f"| {row['latency']}s | {first_line}"
            )


def _read_existing_rows(path: Path) -> tuple[list[dict[str, str]], bool]:
    if not path.exists() or path.stat().st_size == 0:
        return [], False
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        fieldnames = set(reader.fieldnames or [])
        rows = list(reader)
    needs_migration = not {"answer_source", "retry_count"} <= fieldnames
    if needs_migration:
        for row in rows:
            row.setdefault(
                "answer_source",
                "fallback"
                if row.get("used_fallback", "").casefold() in {"1", "true"}
                else "plain",
            )
            row.setdefault("retry_count", "0")
            for field in RESULT_FIELDS:
                row.setdefault(field, "")
    return rows, needs_migration


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Compare Ollama models using AuraMed's patient chat route and "
            "evaluation questions."
        )
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=DEFAULT_MODELS,
        help="Ollama model names to compare.",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        default=PROJECT_ROOT / "data" / "eval_questions.json",
        help="Path to the evaluation question JSON file.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data" / "model_comparison.csv",
        help="Path for the comparison CSV.",
    )
    parser.add_argument(
        "--summary-output",
        type=Path,
        default=PROJECT_ROOT / "data" / "model_comparison_summary.csv",
        help="Path for the per-model summary CSV.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Only run the first N evaluation questions.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=RUNS_PER_QUESTION,
        help=f"Runs per question and model (default: {RUNS_PER_QUESTION}).",
    )
    parser.add_argument(
        "--category",
        choices=("records_only", "general_medical", "mixed", "emergency"),
        help="Run only questions in the selected category.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help=(
            "Override OLLAMA_CHAT_TIMEOUT_SECONDS for this run, in seconds."
        ),
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip model/question/run combinations already present in the output CSV.",
    )
    args = parser.parse_args()
    questions = load_questions(args.questions)
    if args.category:
        questions = [
            question
            for question in questions
            if question["category"] == args.category
        ]
    if args.limit is not None:
        if args.limit < 1:
            parser.error("--limit must be at least 1.")
        questions = questions[: args.limit]
    if args.runs < 1:
        parser.error("--runs must be at least 1.")
    if args.timeout is not None and args.timeout <= 0:
        parser.error("--timeout must be greater than zero.")

    existing_rows, needs_migration = _read_existing_rows(args.output)
    if args.resume and existing_rows:
        completed = {
            (row["model"], row["question_id"], int(row["run_number"]))
            for row in existing_rows
        }
        output_mode = "w" if needs_migration else "a"
        write_header = needs_migration
        preserved_rows = existing_rows if needs_migration else []
    elif needs_migration:
        completed = set()
        output_mode = "w"
        write_header = True
        preserved_rows = existing_rows
    elif args.category and existing_rows:
        selected_question_ids = {question["id"] for question in questions}
        preserved_rows = [
            row
            for row in existing_rows
            if not (
                row["model"] in args.models
                and row["question_id"] in selected_question_ids
                and 1 <= int(row["run_number"]) <= args.runs
            )
        ]
        completed = set()
        output_mode = "w"
        write_header = True
    else:
        completed = set()
        output_mode = "w"
        write_header = True
        preserved_rows = []

    run_chat = build_chat_runner()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open(
        output_mode,
        newline="",
        encoding="utf-8",
    ) as destination:
        writer = csv.DictWriter(destination, fieldnames=RESULT_FIELDS)
        if write_header:
            writer.writeheader()
            writer.writerows(preserved_rows)
            destination.flush()

        for model in args.models:
            for question in questions:
                for run_number in range(1, args.runs + 1):
                    key = (model, question["id"], run_number)
                    if key in completed:
                        print(
                            f"Skipping completed {model} | {question['id']} | "
                            f"run {run_number}"
                        )
                        continue

                    started = time.perf_counter()
                    response, chat_result = run_chat(
                        question,
                        model,
                        args.timeout,
                    )
                    latency = time.perf_counter() - started
                    row = {
                        "model": model,
                        "question_id": question["id"],
                        "run_number": run_number,
                        "answer": response["answer"],
                        "raw_answer": chat_result.raw_answer,
                        "latency": f"{latency:.3f}",
                        "average_latency": "",
                        "used_records": str(response["used_records"]).lower(),
                        "emergency_flag": str(
                            response["emergency_flag"]
                        ).lower(),
                        "sanitizer_triggered": int(
                            chat_result.sanitizer_triggered
                        ),
                        "used_fallback": int(chat_result.used_fallback),
                        "answer_source": chat_result.answer_source,
                        "retry_count": chat_result.retry_count,
                        **{field: "" for field in MANUAL_SCORE_FIELDS},
                    }
                    writer.writerow(row)
                    destination.flush()
                    completed.add(key)
                    print(
                        f"{model} | {question['id']} | run {run_number}/"
                        f"{args.runs} | {latency:.2f}s"
                    )

    rows = _read_result_rows(args.output)
    for row in rows:
        model_rows = [item for item in rows if item["model"] == row["model"]]
        row["average_latency"] = (
            f"{sum(float(item['latency']) for item in model_rows) / len(model_rows):.3f}"
        )
    with args.output.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=RESULT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    summaries = _write_summary(rows, args.summary_output)
    print(f"Wrote {len(rows)} responses to {args.output}")
    print(f"Wrote per-model summary to {args.summary_output}")
    for summary in summaries:
        print(
            f"{summary['model']}: {summary['total runs']} runs, "
            f"sanitizer triggered {summary['sanitizer_triggered %']}%, "
            f"fallback {summary['used_fallback %']}%, "
            f"answer sources tags/plain/suffix/fallback "
            f"{summary['tags %']}/{summary['plain %']}/"
            f"{summary['suffix_heuristic %']}/{summary['fallback %']}%, "
            f"retry rate {summary['retry rate %']}%, "
            f"average latency {summary['average latency']}s, "
            f"reasoning-style answers {summary['reasoning-style answers']}"
        )
    _print_reasoning_rows(rows)
    _print_emergency_results(rows, questions, args.models, args.runs)


if __name__ == "__main__":
    main()
