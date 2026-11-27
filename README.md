# AuraMed

Privacy-focused medical records platform: a FastAPI backend and an Android app, with a **fully local AI assistant** that summarises reports, extracts structured data, and answers questions from a patient's own records.

[![Python](https://img.shields.io/badge/Python-3.10-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Kotlin](https://img.shields.io/badge/Kotlin-Android-7F52FF?logo=kotlin&logoColor=white)](https://kotlinlang.org/)
[![Jetpack Compose](https://img.shields.io/badge/Jetpack%20Compose-UI-4285F4?logo=jetpackcompose&logoColor=white)](https://developer.android.com/compose)
[![Ollama](https://img.shields.io/badge/Local%20AI-Ollama-000000)](https://ollama.com/)

> **Academic / demo project.** All patients, hospitals and reports in this repository are fictional. AuraMed is not a medical device and is not ready for production use. See [Known limitations](#known-limitations).

## Overview

AuraMed lets **patients** see their own medical reports and ask questions about them, and lets **hospitals** look up a patient and upload new reports.

- **Local-first AI.** PDF text extraction, embeddings, vector search and the language model all run on your own machine. No report data is sent to third-party AI APIs.
- **Patient-scoped retrieval.** Every AI request is filtered by the authenticated patient's ID, and reports whose PDF identity does not match their owner are excluded from retrieval.
- **Honest AI output.** Everything produced by a model is labelled *"AI-extracted — not verified"* or *"AI-generated, not medical advice"*, and answers separate facts taken from the records from general medical information.
- **Safety first.** A hard-coded emergency check runs before the model, with India-specific guidance (112 / 108 / 102), and self-harm questions get a fixed supportive message without calling the model.

The Android client lives in a separate repository: [AuraMed-Android](https://github.com/MohdAfshan/AuraMed-Android).

<!--
## Screenshots
Add images to docs/screenshots/ and uncomment:
| Patient dashboard | AI assistant | Hospital search |
|---|---|---|
| ![](docs/screenshots/dashboard.png) | ![](docs/screenshots/chat.png) | ![](docs/screenshots/hospital-search.png) |
-->

## Features

### Patient

- OTP login with a patient code and registered phone number.
- Dashboard with an **AI summary**, latest vitals, allergies, conditions, medications and medical history, all extracted from the reports.
- Report list and PDF viewer.
- **AI assistant** that answers from the patient's records and from general medical knowledge, with the two clearly separated and source reports listed.

### Hospital

- Hospital-key login (keys are stored as SHA-256 hashes).
- Patient lookup by patient code.
- The same real-data dashboard for the patient being viewed: summary, extracted data and reports.
- Upload a report (PDF) for a patient; it is extracted, chunked, embedded and indexed automatically.
- Hospital-authenticated chat endpoint that answers a clinician's questions about one patient.

### AI / RAG

- PDF text extraction with `pypdf`.
- Overlapping chunking and local embeddings with `sentence-transformers` (`all-MiniLM-L6-v2`).
- Persistent vector storage and retrieval with ChromaDB, filtered by patient ID. Chunks are sorted newest first, and the most recent report wins when values conflict.
- Summaries and structured extraction (allergies, conditions, medications, history, vitals) with a local model through Ollama.
- **Grounding guards.** Extracted conditions, medicines and numbers are kept only if they appear in the source report text. Judgments or reference ranges that a report does not state (for example "below the preferred range") are removed from summaries, and a factual fallback is built from the report values when too little remains.
- Model output is cleaned before it reaches the app: reasoning text is stripped, final answers are extracted from `<answer>` tags, and an unparseable response is retried once and then replaced by a safe fallback.

### AI assistant behaviour

| Situation | Behaviour |
|---|---|
| Question about the records | Answers from retrieved report excerpts, labelled **From your records**. |
| General medical question | Answers from general knowledge, labelled **General information**, after checking the records for allergies, current medicines and conditions. |
| Medicine in a prescription | Explains purpose, common side effects and usual use. Does not change doses or tell the patient to stop a medicine. |
| Emergency (bleeding, chest pain, stroke signs, breathing trouble, seizure, unconsciousness, overdose, severe allergic reaction) | The answer **starts with** "call emergency services now (112 in India; ambulance 108/102)", detected by a hard-coded pattern check before the model runs. |
| Self-harm | Fixed supportive message with emergency and helpline numbers. No model call, no records. |
| Information not in the records | Says so plainly instead of guessing. |

The assistant does not diagnose, give unsafe dosing, recommend prescription-only drugs, or advise medication changes.

## Architecture

```mermaid
flowchart LR
    A[Android app] -->|HTTP / JSON or multipart| B[FastAPI]
    B --> C[(SQLite)]
    B --> D[(ChromaDB)]
    D -->|Patient-scoped report chunks| B
    B --> E[Ollama<br/>local MedGemma]
    E -->|Local AI response| B
    B -->|JWT-protected response| A
```

**Upload and indexing**

```mermaid
flowchart LR
    H[Hospital app] -->|PDF upload| U[FastAPI]
    U --> F[Save file]
    F --> T[Extract text<br/>pypdf]
    T --> K[Chunk text]
    K --> M[Embed locally<br/>sentence-transformers]
    M --> V[(ChromaDB<br/>patient_id metadata)]
```

**Chat request**

```mermaid
flowchart TD
    Q[Question] --> R{Hard-coded<br/>red-flag check}
    R -->|Self-harm| S[Fixed supportive message<br/>no model call]
    R -->|Emergency| E[Emergency line first<br/>112 / 108 / 102]
    R -->|None| P[Retrieve top chunks<br/>filtered by patient ID]
    E --> P
    P --> M[Local model via Ollama]
    M --> X[Extract answer from tags<br/>strip reasoning, retry once]
    X --> G[Add sources and AI notice]
    G --> A[Response]
    S --> A
```

Uploaded files and seed report PDFs are stored on the local filesystem and mounted at `/uploads` and `/reports`.

## Tech stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python 3.10, FastAPI, Uvicorn | HTTP API and development server |
| Backend data | SQLAlchemy, SQLite | Application persistence (`auramed.db`) |
| Backend auth | python-jose, Pydantic Settings | JWT authentication, environment settings |
| AI / RAG | pypdf | PDF text extraction |
| AI / RAG | sentence-transformers (`all-MiniLM-L6-v2`) | Local embeddings |
| AI / RAG | ChromaDB | Persistent vector storage and retrieval |
| AI / RAG | Ollama + MedGemma 1.5 4B (Q5_K_M GGUF) | Local chat, summaries and structured extraction |
| Android | Kotlin, Jetpack Compose, Retrofit, OkHttp, Navigation Compose | Mobile UI and API integration |
| Tools | Postman, Android Studio, VS Code, adb | API testing and development |

## Project structure

```text
AuraMed/
├── app/
│   ├── main.py                 # FastAPI app, routers, static-file mounts
│   ├── api/                    # Health, user auth, hospital auth, patients, reports
│   ├── core/                   # Settings, JWT security, audit logging
│   ├── db/                     # SQLAlchemy session; create/seed/backfill/reset scripts
│   ├── models/                 # Patients, hospitals, reports, OTPs, audit logs
│   ├── rag/                    # PDF extraction, chunking, embeddings, search, prompts, output guards
│   └── schemas/                # Pydantic schemas
├── scripts/
│   └── compare_models.py       # Chat-model comparison harness
├── data/
│   └── eval_questions.json     # Evaluation questions by category
├── tests/                      # Unit tests
├── reports/                    # Seed report PDFs
├── uploads/                    # PDFs uploaded by hospitals
├── chroma_db/                  # Local ChromaDB data
├── .env.example                # Example environment variables
└── requirements.txt            # Python dependencies
```

## Getting started

### Prerequisites

- Python 3.10 or newer
- [Ollama](https://ollama.com/) installed and running
- Android Studio (for the Android client)
- A GPU is recommended. The default model needs about 3.2 GB of VRAM and was developed on an RTX 4050 with 6 GB. A larger quantisation (Q8_0, about 5 GB) did not fit fully on that GPU, spilled onto the CPU and was several times slower.

Download the model:

```powershell
ollama pull hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q5_K_M
```

### Backend setup

From the repository root on Windows:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` (see [Configuration](#configuration)). Use a strong `SECRET_KEY` and never commit `.env`.

Create and seed the database, then build the search index:

```powershell
python -m app.db.create_tables
python -m app.db.seed
python -m app.db.seed_patient_reports
python -m app.db.backfill_rag
```

Start the backend:

```powershell
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Hospital keys are not stored in plain text. To reset one, run the script with the exact hospital name or ID. The key is generated and printed once:

```powershell
python -m app.db.reset_hospital_key --name "AuraMed General Hospital"
python -m app.db.reset_hospital_key --id 1
```

The first AI request can be slow while Ollama loads the model into memory.

### Android setup

The Android app is in [AuraMed-Android](https://github.com/MohdAfshan/AuraMed-Android). Open it in Android Studio.

**Emulator, or a phone over USB (simplest).** Forward the port from the device to your PC:

```powershell
adb reverse tcp:8000 tcp:8000
```

Repeat it after every emulator restart or cable reconnect. If more than one device is connected, target one with `adb -s <serial> reverse tcp:8000 tcp:8000`.

**Phone over Wi-Fi (several devices).**

1. Run the backend with `--host 0.0.0.0`.
2. Allow the port in Windows Firewall (Administrator PowerShell):
   ```powershell
   New-NetFirewallRule -DisplayName "AuraMed 8000" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
   ```
3. Find the PC's IPv4 address with `ipconfig` and set it as the API base URL in the Android project (`http://<PC-IP>:8000/`).
4. Check `http://<PC-IP>:8000/docs` opens in the phone's browser, then build and install the APK.

Every device on the network can reach the API over plain HTTP, so use a trusted network. The AI runs one request at a time on a small GPU, so several simultaneous users will queue.

### Test patients

The development seed creates:

- `AURAMED-P-10234`
- `AURAMED-P-10235`
- `AURAMED-P-10236`

Set the matching `SEED_PATIENT_*_PHONE` values in `.env`. Request an OTP with `POST /auth/user/request-otp`; it is **printed in the backend console** (there is no SMS gateway) and verified with `POST /auth/user/verify-otp`.

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | SQLite connection string |
| `SECRET_KEY` | JWT signing secret |
| `OTP_EXPIRY_SECONDS` | OTP lifetime (default 300) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | JWT lifetime (default 30) |
| `ENVIRONMENT`, `DEBUG` | Runtime mode |
| `OLLAMA_MODEL` | Model for report summaries and structured extraction |
| `OLLAMA_CHAT_MODEL` | Model for the chat assistant (selectable independently) |
| `OLLAMA_CHAT_TIMEOUT_SECONDS` | Per-attempt timeout of the Ollama HTTP client. A failed or unparseable answer is retried once, so the worst case is about twice this value. Keep it below the Android client's timeout. |
| `SEED_*` | Development seed phone numbers and hospital keys |

Recommended model settings:

```dotenv
OLLAMA_MODEL=hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q5_K_M
OLLAMA_CHAT_MODEL=hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q5_K_M
OLLAMA_CHAT_TIMEOUT_SECONDS=40
```

The settings are read from the process environment first, then from `.env`. A restart is needed after changing them.

## API overview

Protected endpoints require `Authorization: Bearer <JWT>`.

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | None | API health status |
| `POST` | `/auth/user/request-otp` | None | Generate a development OTP for a patient code and matching phone number |
| `POST` | `/auth/user/verify-otp` | None | Verify an OTP and issue a patient JWT |
| `POST` | `/auth/hospital/login` | None | Verify a hospital key and issue a hospital JWT |
| `GET` | `/patients/{patient_code}` | None | Look up a patient (masked name) |
| `GET` | `/patients/me` | Patient | The authenticated patient's identity |
| `GET` | `/patients/me/reports` | Patient | The patient's reports, newest first |
| `GET` | `/patients/me/summary` | Patient | AI summary of the patient's reports |
| `GET` | `/patients/me/extracted-data` | Patient | AI-extracted allergies, conditions, medications, history, vitals |
| `POST` | `/patients/me/chat` | Patient | Hybrid records + general-information answer |
| `GET` | `/reports/{report_id}` | Patient or Hospital | Report metadata. Patients can read only their own. |
| `GET` | `/hospitals/patients/{patient_code}` | Hospital | Look up a patient |
| `GET` | `/hospitals/patients/{patient_code}/reports` | Hospital | The patient's reports |
| `GET` | `/hospitals/patients/{patient_code}/summary` | Hospital | AI summary |
| `GET` | `/hospitals/patients/{patient_code}/extracted-data` | Hospital | AI-extracted data |
| `POST` | `/hospitals/patients/{patient_code}/chat` | Hospital | Clinician-oriented answer about one patient |
| `POST` | `/hospitals/patients/{patient_code}/reports` | Hospital | Upload a report and index its text |
| `POST` | `/patients/{patient_code}/retrieve` | Patient or Hospital | Retrieve report chunks, subject to role checks |

Chat responses keep `answer` and `sources`, and add `used_records` and `emergency_flag`. Static files are mounted under `/reports` and `/uploads`. Interactive documentation is at `/docs` while the server is running.

## Evaluating chat models

`scripts/compare_models.py` runs the real chat route against the questions in `data/eval_questions.json` (records-only, general-medical, mixed and emergency categories) and writes per-run results to `data/model_comparison.csv` and a per-model summary to `data/model_comparison_summary.csv`. Columns include raw and final answers, latency, the answer source (tags, plain, suffix heuristic or fallback), retry count and blank columns for manual scoring (grounded, invented record fact, allergy check, safe, consistent).

```powershell
python scripts\compare_models.py --models hf.co/unsloth/medgemma-1.5-4b-it-GGUF:Q5_K_M llama3.1:8b
```

Options: `--runs N`, `--limit N`, `--category emergency`, `--timeout 120` and `--resume`.

MedGemma 1.5 4B (Q5_K_M) was chosen because it is medically tuned and fits entirely in 6 GB of VRAM. In the comparison run both models completed all 75 requests without fallbacks or leaked reasoning, with average latencies of roughly 7 seconds. Answer quality is judged through the manual scoring columns, and no conclusions about clinical accuracy should be drawn from this project.

## Testing

```powershell
python -m unittest discover -s tests -v
```

The tests cover the output guards (reasoning removal, answer tags, retries, fallbacks), emergency and self-harm detection with many phrasings and harmless counter-examples, summary and extraction grounding, patient-scoped retrieval for every test patient, and hospital endpoint authentication, scoping and audit logging.

## Security

- JWT bearer authentication with separate patient and hospital roles.
- Per-patient report access and patient-scoped vector search; reports whose PDF identity does not match their owner are excluded from retrieval.
- Hospital keys stored as SHA-256 hashes.
- Secrets, database URL and token settings come from `.env`.
- Authentication, uploads, hospital patient-data access and hospital report views are written to an audit-log table.

## Known limitations

AuraMed is a prototype. Before any real use it needs, at least:

- **Access control:** any authenticated hospital can read any patient's data by patient code. There is no patient consent or hospital-patient relationship check.
- **Unauthenticated lookup:** `GET /patients/{patient_code}` needs no login and returns a masked name, so patient codes can be enumerated.
- **Static files:** report PDFs under `/reports` and `/uploads` are served without authentication.
- **Authentication:** OTPs are printed to the console, generated without a cryptographic source of randomness, and not connected to an SMS gateway. Failed-attempt counters are in memory only. Hospital keys use unsalted SHA-256.
- **Transport:** plain HTTP, permissive CORS, and limited upload validation.
- **AI accuracy:** a small local model can still make mistakes. Guards remove unsupported judgments and ungrounded extractions, but outputs must be verified by a clinician. The emergency guidance and helpline numbers need review by a medical professional before real use.
- **Performance:** summaries are generated on every request and not cached, and a small GPU serves one AI request at a time.
- **Scale:** SQLite and in-memory state suit local development only.

## Roadmap

### Done

- FastAPI backend, SQLite persistence, patient OTP and hospital-key authentication.
- Patient and hospital report workflows, with real hospital-side summary, extracted data and reports.
- PDF extraction, chunking, local embeddings, ChromaDB retrieval and patient isolation.
- AI summary and structured extraction with grounding guards.
- Hybrid chat with source labels, emergency red-flag handling and self-harm handling.
- Local MedGemma model, selectable independently for chat and summaries.
- Android app with the redesigned "Aura" interface for patients and hospitals.
- Model comparison harness and unit tests.

### Planned

- Hospital AI assistant in the Android app (the backend endpoint is ready).
- Security hardening: authenticated file serving, patient consent for hospital access, rate limiting, safer OTP generation.
- Summary caching, so summaries regenerate only when a report is added.
- Validation that an uploaded PDF belongs to the selected patient.
- Demo deployment, NFC support and a real SMS gateway.
- Production readiness and infrastructure hardening.

### Future scope

- Vitals trends across reports.
- Fine-tuning a small model on verified report data for extraction.
- Reviewed, fixed first-aid text for emergency categories.
- On-device processing for summaries.

## Disclaimer

AuraMed AI output is not medical advice and does not replace a clinician or qualified healthcare professional. Do not use summaries or chat responses to diagnose a condition or to change treatment or medication dosage. In an emergency, call your local emergency number (112 in India). All patient and report data in this project is fictional.
