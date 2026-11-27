import logging
from datetime import datetime
from pathlib import Path
from shutil import copyfileobj

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    TokenPayload,
    bearer_scheme,
    get_current_hospital,
    get_current_patient,
)
from app.core.audit import log_action
from app.core.config import BASE_DIR
from app.db.session import get_db
from app.models import MedicalReport, Patient
from app.models.medical_report import ReportType
from app.rag.chunking import chunk_text
from app.rag.extraction import extract_text_from_file
from app.rag.llm import (
    ChatAnswerResult,
    answer_question,
    detect_emergency,
    extract_structured_data,
    generate_summary,
    self_harm_fixed_answer,
)
from app.rag.vector_store import add_chunks, query_chunks
from app.schemas.medical_report import MedicalReportResponse

router = APIRouter(tags=["reports"])
logger = logging.getLogger(__name__)


class MedicalReportSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    report_type: ReportType
    title: str
    created_at: datetime


class HospitalPatientLookup(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    patient_code: str
    full_name: str


class RetrieveQuery(BaseModel):
    query: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Message must not be empty")
        return value


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> TokenPayload:
    try:
        return get_current_patient(credentials)
    except HTTPException as patient_error:
        try:
            return get_current_hospital(credentials)
        except HTTPException:
            raise patient_error


@router.get(
    "/patients/me/reports",
    response_model=list[MedicalReportSummary],
)
def get_my_reports(
    current: TokenPayload = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> list[MedicalReport]:
    patient = _require_patient(
        db.scalar(select(Patient).where(Patient.id == current.patient_id))
    )
    return _reports_for_patient(patient, db)


@router.get("/patients/me/summary")
def get_my_summary(
    current: TokenPayload = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> dict[str, str | int]:
    patient = db.scalar(select(Patient).where(Patient.id == current.patient_id))
    return _summary_for_patient(_require_patient(patient))


@router.post("/patients/me/chat")
def chat_with_my_records(
    body: ChatRequest,
    current: TokenPayload = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> dict:
    patient = db.scalar(select(Patient).where(Patient.id == current.patient_id))
    response, _ = _chat_for_patient(body, _require_patient(patient), db)
    return response


def _chat_with_my_records(
    body: ChatRequest,
    current: TokenPayload,
    db: Session,
) -> tuple[dict, ChatAnswerResult]:
    patient = db.scalar(select(Patient).where(Patient.id == current.patient_id))
    return _chat_for_patient(body, _require_patient(patient), db)


def _chat_for_patient(
    body: ChatRequest,
    patient: Patient,
    db: Session,
    audience: str = "patient",
) -> tuple[dict, ChatAnswerResult]:

    emergency_flag, suicidal_thoughts = detect_emergency(body.message)
    if suicidal_thoughts:
        chat_result = self_harm_fixed_answer(audience)
        return (
            {
                "answer": chat_result.answer,
                "sources": [],
                "used_records": False,
                "emergency_flag": True,
            },
            chat_result,
        )

    chunks = query_chunks(
        patient.id,
        patient.patient_code,
        patient.full_name,
        body.message,
        top_k=6,
    )

    chunks = sorted(
        chunks,
        key=lambda chunk: str(chunk.get("report_date", "")),
        reverse=True,
    )

    chat_result = answer_question(
        body.message,
        [chunk["text"] for chunk in chunks],
        emergency_flag=emergency_flag,
        suicidal_thoughts=suicidal_thoughts,
        audience=audience,
    )

    sources = []
    seen_report_ids = set()
    for chunk in chunks:
        report_id = chunk["report_id"]
        if report_id in seen_report_ids:
            continue
        seen_report_ids.add(report_id)
        sources.append(
            {
                "report_title": str(chunk["report_title"]),
                "report_date": str(chunk["report_date"]),
            }
        )

    return (
        {
            "answer": chat_result.answer,
            "sources": sources,
            "used_records": bool(chunks),
            "emergency_flag": emergency_flag,
        },
        chat_result,
    )


@router.get("/patients/me/extracted-data")
def get_my_extracted_data(
    current: TokenPayload = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> dict:
    patient = db.scalar(select(Patient).where(Patient.id == current.patient_id))
    return _extracted_data_for_patient(_require_patient(patient))


def _require_patient(patient: Patient | None) -> Patient:
    if patient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Patient not found",
        )
    return patient


def _reports_for_patient(patient: Patient, db: Session) -> list[MedicalReport]:
    return list(
        db.scalars(
            select(MedicalReport)
            .where(MedicalReport.patient_id == patient.id)
            .order_by(MedicalReport.created_at.desc())
        ).all()
    )


def _summary_for_patient(patient: Patient) -> dict[str, str | int]:
    chunks = query_chunks(
        patient.id,
        patient.patient_code,
        patient.full_name,
        "patient medical history conditions medications allergies findings",
        top_k=10,
    )
    if not chunks:
        return {
            "summary": "There isn't enough report data yet to generate a summary.",
            "based_on_reports": 0,
        }
    return {
        "summary": generate_summary(
            patient.full_name,
            [chunk["text"] for chunk in chunks],
        ),
        "based_on_reports": len({chunk["report_id"] for chunk in chunks}),
    }


def _extracted_data_for_patient(patient: Patient) -> dict:
    chunks = query_chunks(
        patient.id,
        patient.patient_code,
        patient.full_name,
        "patient medical history conditions medications allergies findings",
        top_k=10,
    )
    if not chunks:
        data = {
            "allergies": [],
            "conditions": [],
            "medications": [],
            "history": [],
            "vitals": [],
        }
    else:
        data = extract_structured_data([chunk["text"] for chunk in chunks])
    return {"ai_extracted": True, "data": data}


@router.get(
    "/reports/{report_id}",
    response_model=MedicalReportResponse,
)
def get_report(
    report_id: int,
    current: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MedicalReport:
    report_query = select(MedicalReport).where(MedicalReport.id == report_id)
    if current.role == "patient":
        report_query = report_query.where(
            MedicalReport.patient_id == current.patient_id
        )
    elif current.role != "hospital":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Patient or hospital access required",
        )
    report = db.scalar(report_query)
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Report not found",
        )

    if current.role == "hospital":
        log_action(
            db,
            actor_type="hospital",
            actor_id=str(current.sub),
            action=f"hospital_report_view:{report.patient.patient_code}",
            target_patient_id=report.patient_id,
        )
    return report


@router.get(
    "/hospitals/patients/{patient_code}",
    response_model=HospitalPatientLookup,
)
def get_hospital_patient(
    patient_code: str,
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> Patient:
    patient = db.scalar(select(Patient).where(Patient.patient_code == patient_code))
    if patient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Patient not found",
        )

    return patient


def _hospital_patient_access(
    patient_code: str,
    current: TokenPayload,
    db: Session,
    action: str,
) -> Patient:
    patient = _require_patient(
        db.scalar(select(Patient).where(Patient.patient_code == patient_code))
    )
    log_action(
        db,
        actor_type="hospital",
        actor_id=str(current.sub),
        action=f"{action}:{patient.patient_code}",
        target_patient_id=patient.id,
    )
    return patient


@router.get(
    "/hospitals/patients/{patient_code}/reports",
    response_model=list[MedicalReportSummary],
)
def get_hospital_patient_reports(
    patient_code: str,
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> list[MedicalReport]:
    patient = _hospital_patient_access(
        patient_code, current, db, "hospital_patient_reports"
    )
    return _reports_for_patient(patient, db)


@router.get("/hospitals/patients/{patient_code}/summary")
def get_hospital_patient_summary(
    patient_code: str,
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> dict[str, str | int]:
    patient = _hospital_patient_access(
        patient_code, current, db, "hospital_patient_summary"
    )
    return _summary_for_patient(patient)


@router.get("/hospitals/patients/{patient_code}/extracted-data")
def get_hospital_patient_extracted_data(
    patient_code: str,
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> dict:
    patient = _hospital_patient_access(
        patient_code, current, db, "hospital_patient_extracted_data"
    )
    return _extracted_data_for_patient(patient)


@router.post("/hospitals/patients/{patient_code}/chat")
def chat_with_hospital_patient(
    patient_code: str,
    body: ChatRequest,
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> dict:
    patient = _hospital_patient_access(
        patient_code, current, db, "hospital_patient_chat"
    )
    response, _ = _chat_for_patient(body, patient, db, audience="clinician")
    return response


@router.post(
    "/hospitals/patients/{patient_code}/reports",
    response_model=MedicalReportResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_report(
    patient_code: str,
    report_type: ReportType = Form(...),
    title: str = Form(...),
    file: UploadFile = File(...),
    current: TokenPayload = Depends(get_current_hospital),
    db: Session = Depends(get_db),
) -> MedicalReport:
    patient = db.scalar(select(Patient).where(Patient.patient_code == patient_code))
    if patient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Patient not found",
        )

    filename = Path(file.filename or "").name
    if not filename or filename in {".", ".."}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid file name is required",
        )

    upload_directory = BASE_DIR / "uploads" / patient.patient_code
    upload_directory.mkdir(parents=True, exist_ok=True)
    upload_path = upload_directory / filename
    with upload_path.open("wb") as destination:
        copyfileobj(file.file, destination)

    report = MedicalReport(
        patient_id=patient.id,
        hospital_id=current.hospital_id,
        report_type=report_type,
        title=title,
        file_path=upload_path.relative_to(BASE_DIR).as_posix(),
    )
    db.add(report)
    db.flush()

    log_action(
        db,
        actor_type="hospital",
        actor_id=str(current.sub),
        action="report_upload",
        target_patient_id=patient.id,
    )
    db.refresh(report)

    try:
        extracted_text = extract_text_from_file(str(upload_path))
        if extracted_text:
            chunks = chunk_text(extracted_text)
            add_chunks(
                patient.id,
                patient.patient_code,
                report.id,
                report.title,
                chunks,
                report.created_at,
            )
    except Exception:
        logger.exception("Failed to ingest report %s", report.id)

    return report


@router.post("/patients/{patient_code}/retrieve")
def retrieve_patient_chunks(
    patient_code: str,
    body: RetrieveQuery,
    current: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    patient = db.scalar(select(Patient).where(Patient.patient_code == patient_code))
    if patient is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Patient not found",
        )

    if current.role == "patient" and current.patient_id != patient.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Patient access denied",
        )

    return query_chunks(
        patient.id,
        patient.patient_code,
        patient.full_name,
        body.query,
    )