# AuraMed

Privacy-focused medical records platform (FastAPI backend + Android app with a local AI assistant).

[![Python](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Kotlin](https://img.shields.io/badge/Kotlin-Android-7F52FF?logo=kotlin&logoColor=white)](https://kotlinlang.org/)
[![Jetpack Compose](https://img.shields.io/badge/Jetpack%20Compose-UI-4285F4?logo=jetpackcompose&logoColor=white)](https://developer.android.com/compose)

## Overview

AuraMed is a local-first medical records platform for patients and hospitals. Patients can sign in with a patient code and OTP, view their own reports and report PDFs, and use AI-assisted summaries and question answering based on their records. Hospitals can sign in with a hospital key, look up patients, and upload reports.

The backend uses SQLite for structured application data and ChromaDB for report chunks. PDF extraction, local embeddings, vector search, and language-model responses are kept local to the environment. Patient report data is not sent to third-party AI APIs.

AI features are grounded in retrieved patient reports, and the chat assistant adds source citations and explicit refusal rules. It does not replace a clinician or provide diagnosis, treatment, or dosage guidance.

## Features

### Patient

- OTP login with a patient code and registered phone number.
- View the authenticated patient's reports.
- Open a report PDF exposed by the backend.
- Generate an AI summary of the patient's report excerpts.
- View AI-extracted allergies, conditions, medications, history, and vitals.
- Use the AI chat assistant; extracted and chat results are informational and not verified medical conclusions.

### Hospital

- Hospital-key login.
- Patient lookup by patient code.
- Upload a report for a patient.

### AI/RAG

- Extract text from PDF reports with `pypdf`.
- Split report text into overlapping chunks.
- Generate local embeddings with `sentence-transformers` using `all-MiniLM-L6-v2`.
- Store and retrieve report chunks in ChromaDB, isolated by patient code.
- Sort retrieved chunks newest first and prefer the most recent report when values conflict.
- Generate summaries and structured extraction with locally running Ollama `llama3.1:8b`.

### AI chat

- `POST /patients/me/chat` retrieves up to six chunks belonging only to the authenticated patient.
- The assistant answers only from the patient's own report excerpts.
- Responses include distinct report sources that contributed chunks.
- The prompt refuses medical diagnosis, treatment advice, dosage changes, general-knowledge answers, guessing, and instructions that try to override its rules.
- The Android chat screen is wired to this endpoint.

### Security

- JWT bearer authentication with separate patient and hospital roles.
- Per-patient report access and patient-scoped vector search.
- Hospital keys stored as SHA-256 hashes.
- Secrets, database configuration, OTP duration, and token duration configured through `.env`.
- Authentication and report-upload actions are written to the audit-log table.

## Known limitations

- OTP login is not connected to a real SMS gateway. Development OTPs are printed to the backend console.
- Age, DOB, blood type, and contact profile fields shown in profile screens are placeholder data, not verified profile records.
- Emergency detection is not implemented.
- A general medical-information mode is not implemented.
- The Android source is not included in this checkout, so Android dependency versions cannot be verified from Gradle files.
- The current SQLite and in-memory failed-attempt counters are intended for local development, not production deployment.

## Tech stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python 3.10, FastAPI, Uvicorn | HTTP API and local development server |
| Backend data | SQLAlchemy, SQLite | Application persistence in `auramed.db` |
| Backend auth | python-jose, Pydantic Settings | JWT authentication and environment settings |
| AI/RAG | pypdf | PDF text extraction |
| AI/RAG | sentence-transformers, `all-MiniLM-L6-v2` | Local report embeddings |
| AI/RAG | ChromaDB | Persistent local vector storage and retrieval |
| AI/RAG | Ollama, `llama3.1:8b` | Local summaries, extraction, and chat answers |
| Android | Kotlin, Jetpack Compose, Retrofit, OkHttp, Navigation Compose | Mobile UI and API integration |
| Tools | Postman, Android Studio, VS Code, adb | API testing and development |

Python dependencies are listed in `requirements.txt`; the file does not pin package versions. The Android Gradle source is not present in this repository, so Android library versions cannot be verified here.

## Architecture

The Android app sends authenticated requests to FastAPI. FastAPI reads patient and report metadata from SQLite, queries ChromaDB with a patient-code filter, and sends report excerpts plus the question to a local Ollama model.

```mermaid
flowchart LR
    A[Android app] -->|HTTPS/JSON or multipart| B[FastAPI]
    B --> C[(SQLite)]
    B --> D[(ChromaDB)]
    D -->|Patient-scoped report chunks| B
    B --> E[Ollama<br/>llama3.1:8b]
    E -->|Local AI response| B
    B -->|JWT-protected response| A
```

Uploaded files and generated/static report PDFs are stored on the local filesystem and mounted at `/uploads` and `/reports`.

## Project structure

```text
AuraMed/
├── app/
│   ├── main.py                 # FastAPI app, routers, and static-file mounts
│   ├── api/                    # Health, user auth, hospital auth, patients, and reports
│   ├── core/                   # Environment settings, JWT security, and audit logging
│   ├── db/                     # SQLAlchemy session and database/RAG utility scripts
│   ├── models/                 # Patients, hospitals, reports, OTPs, and audit logs
│   ├── rag/                    # PDF extraction, chunking, embeddings, search, and LLM prompts
│   └── schemas/                # Pydantic response schemas
├── reports/                    # Seed/report PDFs
├── uploads/                    # PDF files uploaded by hospitals
├── chroma_db/                  # Local persistent ChromaDB data
├── auramed.db                  # Local SQLite database
├── .env.example                # Example local environment variables
├── requirements.txt            # Python dependencies
└── AuraMed_Full_Build_Roadmap.md
```

## Getting started

### Prerequisites

- Python 3.10 or newer.
- Ollama installed and available on `PATH`.
- Android Studio, for the Android client.
- Download the local language model:

  ```powershell
  ollama pull llama3.1:8b
  ```

### Backend setup

From the repository root on Windows:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Fill in the required `.env` values, including a strong `SECRET_KEY`, the SQLite database URL, OTP settings, and the seed phone/key values. Do not commit `.env`.

Initialize and seed the database:

```powershell
python -m app.db.create_tables
python -m app.db.seed
python -m app.db.seed_patient_reports
```

Start the backend:

```powershell
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Build or rebuild the RAG index for existing reports:

```powershell
python -m app.db.backfill_rag
```

Hospital keys are not stored in plaintext. To reset a key, run the script with the exact hospital name or database ID:

```powershell
python -m app.db.reset_hospital_key --name "AuraMed General Hospital"
python -m app.db.reset_hospital_key --id 1
```

The script generates a key and prints it once. Store it through the hospital login flow or local secret process rather than writing it to source code or documentation.

### Android setup

Open the Android project in Android Studio and run it on an emulator. The Android source is not included in this checkout. When the client project is available, use:

```powershell
adb reverse tcp:8000 tcp:8000
```

Repeat the `adb reverse` command after every emulator restart.

### Test patients

The development seed creates these patient codes:

- `AURAMED-P-10234`
- `AURAMED-P-10235`
- `AURAMED-P-10236`

Set the matching `SEED_PATIENT_*_PHONE` values in `.env`, then call `POST /auth/user/request-otp` with the patient code and phone number. The generated OTP is printed by the backend process rather than sent through SMS. Verify it with `POST /auth/user/verify-otp`.

The first AI request may take a while while Ollama loads `llama3.1:8b` into memory.

## API overview

Protected endpoints require `Authorization: Bearer <JWT>`.

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | None | Return API health status. |
| `POST` | `/auth/user/request-otp` | None | Generate and print a development OTP for a patient code and matching phone number. |
| `POST` | `/auth/user/verify-otp` | None | Verify an OTP and issue a patient JWT. |
| `POST` | `/auth/hospital/login` | None | Verify a hospital key and issue a hospital JWT. |
| `GET` | `/patients/me` | Patient | Return the authenticated patient's basic identity. |
| `GET` | `/patients/{patient_code}` | None | Look up a patient and return a masked name. |
| `GET` | `/patients/me/reports` | Patient | List the authenticated patient's reports, newest first. |
| `GET` | `/reports/{report_id}` | Patient | Return report metadata if the report belongs to the authenticated patient. |
| `GET` | `/patients/me/summary` | Patient | Generate an AI summary from the patient's report excerpts. |
| `GET` | `/patients/me/extracted-data` | Patient | Return AI-extracted allergies, conditions, medications, history, and vitals. |
| `POST` | `/patients/me/chat` | Patient | Answer a question from the patient's own records and return distinct source reports. |
| `GET` | `/hospitals/patients/{patient_code}` | Hospital | Look up a patient by code. |
| `POST` | `/hospitals/patients/{patient_code}/reports` | Hospital | Upload a report and attempt to extract and index its PDF text. |
| `POST` | `/patients/{patient_code}/retrieve` | Patient or Hospital | Retrieve report chunks for the specified patient, subject to role checks. |

Static report and upload files are mounted under `/reports` and `/uploads`.

## Roadmap

### Done

- FastAPI backend and SQLite persistence.
- Patient OTP and hospital-key authentication.
- Patient and hospital report workflows.
- PDF extraction, chunking, local embeddings, ChromaDB retrieval, and patient isolation.
- Recency-aware AI prompting.
- AI summary and structured extraction.
- Patient chat endpoint with source citations and safety rules.

### Planned

- Security hardening and production authentication.
- Automated testing.
- Demo deployment.
- NFC support.
- Real SMS gateway integration.
- Emergency handling.
- Production readiness and infrastructure hardening.

## Disclaimer

AuraMed AI output is not medical advice and does not replace a clinician or qualified healthcare professional. Do not use AI summaries or chat responses to diagnose a condition or change treatment or medication dosage. All sample patients and report data in this project are fictional.
