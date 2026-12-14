# MaintiDoc: local deployment with Docker Compose

Three services on this machine only (every port is bound to `127.0.0.1`):

| Service | Role | Port |
|---|---|---|
| `qdrant` | vector store; existing volume `mantidoc_youssef_qdrant_storage` | 6333 |
| `backend` | FastAPI, 1 worker, MCP maintenance server as a subprocess | 8000 |
| `frontend` | Streamlit; talks to `http://backend:8000` only | 8501 |
| `mlflow` (optional, profile `tracking`, **stopped by default**) | experiment tracking of saved evaluation results (Task 7.2) | 5000 |

- **Backend only:** it alone loads the models, reads the Groq key and opens the databases.
- **Frontend:** it gets no key, no database and no model.
- **Ollama:** stays on the Windows host. The backend reaches it at `http://host.docker.internal:11434`.

> Never run `docker compose down -v`. It deletes the volumes: vectors, documents, accounts, policies and tickets.

**Commands:** all of them are PowerShell, run from `C:\Users\hp\mantidoc_youssef`.

## Data and cache locations
| What | Where (container) | Docker volume / host path |
|---|---|---|
| Vectors | `/qdrant/storage` | `mantidoc_youssef_qdrant_storage` (existing) |
| Documents: PDFs, figures, version registry (`documents/<id>/current.json`, `<sha16>/…`) | `/app/data/documents` | `mantidoc_youssef_maintidoc_data` |
| Accounts and sessions; document policies | `/app/data/auth/auth.db`, `document_policies.db` | same volume |
| Maintenance database (equipment, events, tickets, drafts) | `/app/data/maintenance/maintenance.db` | same volume |
| Upload temp files | `/app/data/uploads/tmp` | same volume |
| Model cache: BGE-M3, CLIP ViT-B-32, Qwen3-0.6B tokenizer (optional reranker) | `/models/huggingface/hub` | `mantidoc_youssef_maintidoc_models` |
| OCR languages (fra, eng) | `/opt/tessdata` (read-only) | `.\tessdata` |
| Operational request log (Task 7.2): `requests.jsonl` + rotated `.1`…`.5` | `/app/ops` (backend) | `mantidoc_youssef_maintidoc_ops` |
| Tracking metadata (SQLite `mlflow.db`) and artifacts | `/mlflow` (mlflow service only) | `mantidoc_youssef_mlflow_data` (created on first `--profile tracking` start) |
| Saved evaluation results (import source) | `/eval` (mlflow-import, read-only) | `.\eval\task_6_1` |
| Backups | `/backups` | `.\docker-backups\` |

- Stored image paths stay relative (`data/documents/...`), so they resolve under `/app`.
- Nothing above is in the images.

## First installation (new machine, no existing data)
1. Put the Groq key in `.env` yourself. Copy the placeholders from `.env.example`; never commit `.env`.
2. Build and prepare the models once:
   ```powershell
   docker compose build
   # Copy the models from an existing Hugging Face cache ("hub" folder), read-only:
   $env:MAINTIDOC_HOST_HF_CACHE = "$env:USERPROFILE\.cache\huggingface\hub"
   docker compose --profile setup run --rm models-init
   # With no local cache: ONE-TIME download (~3.6 GB), then the same offline check:
   # docker compose --profile setup run --rm models-init --allow-download
   ```
   - `models-init` checks that each model loads offline, then writes the marker `.maintidoc_models_ready`.
   - The backend switches to offline mode only when that marker exists.
   - Add `--with-reranker` for the optional reranker (2.2 GB; disabled by default, loaded only when requested).
3. Start the services, then do the explicit initialisation (none of it happens automatically):
   ```powershell
   docker compose up -d
   docker compose exec backend python maintenance_db.py init      # empty maintenance database
   docker compose exec backend python doc_access.py init          # default policies, ONCE (never at startup)
   docker compose exec backend python auth.py create-user <name> --role admin   # password typed, hidden
   ```
   - No default account is ever created.
   - A missing policy store makes document access answer 503. It never restores grants silently.
4. Open http://127.0.0.1:8501. Upload PDFs as admin (Administration tab).

## Using the existing Windows working data (done once, 2026-12-08)
The Windows working data (`.\data`) is **copied** into the volume; the source is mounted read-only and left unchanged:
```powershell
# 1. Stop the Windows backend and Streamlit (.venv) if they are running.
# 2. Back up first: consistent SQLite copies, documents archive, Qdrant snapshots:
$env:MAINTIDOC_DATA_DIR = "data"; $env:MAINTIDOC_BACKUP_DIR = "docker-backups"; $env:QDRANT_URL = "http://127.0.0.1:6333"
.venv\Scripts\python docker\backup.py
Remove-Item Env:MAINTIDOC_DATA_DIR, Env:MAINTIDOC_BACKUP_DIR, Env:QDRANT_URL
# 3. Import (refused if the volume already holds data):
docker compose run --rm --no-deps -v "${PWD}\data:/import:ro" backend python docker/import_working_data.py
docker compose up -d
```
- The vectors are not copied: the existing Qdrant volume is reused.
- After the import, the Docker volume and `.\data` are **separate copies**. Use one deployment at a time:
  - the Windows app and the containers use the same ports;
  - they share the same Qdrant, so a document ingested from one side would have its files only on that side.

## Daily operations
```powershell
docker compose up -d                       # start (or apply a configuration change)
docker compose ps                          # state and health checks
docker compose logs -f backend             # logs (also: frontend, qdrant); Ctrl+C to quit
docker compose stop                        # stop without deleting anything
docker compose stop backend frontend       # free memory, keep Qdrant running
docker compose exec backend python auth.py list   # other CLIs: set-role, disable, ...
```
- **Health checks:** they are light. Backend `GET /health` and Streamlit `/_stcore/health` make one local HTTP request each; Qdrant gets a TCP check. No model is loaded and Groq is never called.
- **Rebuild after a code change:** `docker compose build; docker compose up -d`. The data and model volumes are kept.
- **CLIs that load models** (e.g. `ingest.py`): add `-e HF_HUB_OFFLINE=1`. Prefer the UI upload.

## Operational monitoring (Task 7.2, always on, inside the backend)
- **What is recorded:** one JSON line per completed `POST /query` (answered, refused, rejected or failed) in `/app/ops/requests.jsonl`. Fields come from a fixed allowlist (`ops_metrics.FIELDS`):
  - server request ID (also returned as the `X-Request-ID` header) and UTC timestamp;
  - HTTP status, outcome, final status, typed failure reason, route, role, `document_scoped` (true/false only);
  - degraded flag and error kind, deterministic flag;
  - durations: total, handler, planning, retrieval, maintenance, generation;
  - provider, model, provider calls, failed provider calls, rate-limited flag, MCP calls;
  - prompt/completion tokens **only when the provider reported them** (otherwise `null`).
- **Never recorded:** questions, answers, source text, document IDs or filenames, user names, passwords, bearer tokens, API keys. Early refusals (401/403/404/422) are recorded with a typed code only; `unknown_document` and `forbidden` do not say which document. The security audit log (stderr, `maintidoc.api`) is separate and unchanged.
- **Where to see it:** Streamlit, as an admin → **Administration · supervision (métriques opérationnelles)**, or `GET /admin/monitoring` with an admin bearer token (`accounts.admin` permission; reader/technician get 403, anonymous 401). It reads the in-memory window only: no model loading and no provider call.
- **Window:** the last `MAINTIDOC_OPS_WINDOW` requests (default 500). The panel shows the window size, the number of requests in it and their time range.
- **Survives restart:** yes. At startup the window is reloaded from the rotated files on the volume. Requests older than the window, or than the oldest kept file, are lost.
- **Retention (production defaults):** `MAINTIDOC_OPS_LOG_MAX_BYTES=1000000` and `MAINTIDOC_OPS_LOG_BACKUPS=5`, so at most 6 files (current + 5) ≈ 6 MB, about 9 000 records at ~615 bytes each. Override them in `.env` if needed.
- **Logging failure:** questions still work. `/status` reports `ops_logging: degraded`, the panel shows a warning with the error count, and one line `maintidoc.ops WARNING …` (error type only) appears in `docker compose logs backend`. Metrics then stay in memory only until the next restart.
- **Metric definitions** (also in the panel under “Afficher les définitions”):
  - **outcome**:
    - `ok` = valid result (answered, clarification, insufficient evidence, draft, unknown equipment);
    - `refused` = 401/403/404 or role/access refusal;
    - `rejected` = 422, 409 stale version, 503 busy;
    - `failed` = no valid result (provider/validation/retrieval errors, 5xx).
  - **provider calls**: inference calls of the whole request (planner + every generation attempt, failed ones included). 0 when refused before the workflow; missing when the workflow failed without a final state.
  - **latency**: `total` = workflow wall time, `handler` = whole `/query` handler. Stages are measured only for requests that ran them; `n_missing` counts the others. A maintenance-only answer therefore has no retrieval time; that is “non mesuré”, not 0.
  - **tokens**: provider-reported usage of the **final generation round only** (the planner and earlier rounds are not counted). Missing when not reported, never 0.
  - **degraded**: Task 6.3 mode. The optional second round failed (rate limit/unavailable) and the round-1 result was kept.

## Experiment tracking with MLflow (optional, profile `tracking`)
MLflow 3.18.0 runs from its own image `maintidoc-mlflow:7.2` with its own pinned dependencies (`docker/mlflow/requirements.txt` + `constraints.txt`). The backend image does not contain MLflow and the app has no MLflow variable or dependency.
- **Mounts:** MLflow gets only its own volume (`/mlflow`) and `.\docker-backups` (`/backups`). The importer gets `.\eval\task_6_1` read-only. No account database, document storage, `.env` or key is mounted.
- **No autologging or prompt/response tracing.** The only writer is the explicit import command below.
```powershell
docker compose --profile tracking up -d mlflow          # start (~1 min on first start: DB migration)
#   UI: http://127.0.0.1:5000   (127.0.0.1 only)
docker compose --profile tracking run --rm mlflow-import --dry-run          # show what would be imported
docker compose --profile tracking run --rm mlflow-import                    # import every scored run in eval\task_6_1\runs
docker compose --profile tracking run --rm mlflow-import --run-id after-6-4-targeted   # one run (repeatable option)
docker compose --profile tracking stop mlflow           # stop to free ~400 MiB; data stays in the volume
```
- **What an import stores:**
  - **tags and params:**
    - source run ID, code and config hashes;
    - frozen case-set hash and the actual evaluated case IDs;
    - model and generation settings (allowlist);
  - **metrics:**
    - pass/partial/fail/execution-error counts;
    - degraded cases;
    - evidence coverage and citation support as `.numerator` + `.denominator` + `.rate`, where the rate is written only when the denominator > 0;
    - provider calls across all attempts, attempts and explicit retries;
    - latency/token distributions (`n`, median, min, max);
  - **artifacts:** sanitized `evaluation/{evaluation_manifest.json, cases.json, cases.csv, attempts.json, import_info.json}`.
- **Never stored:** raw prompts, PDF excerpts, search queries, free-text review notes, question text, error messages, credentials, tokens, account details or environment dumps. The importer refuses a run if a key/bearer/password pattern still appears after sanitizing.
- **Unavailable values** are left out, never written as 0. They are listed in the tag `metrics.unavailable`. Example: `degraded_cases` for `baseline-v1`, which predates Task 6.3.
- **Full vs targeted:**
  - runs where all 16 cases were attempted go to the experiment `maintidoc-eval · full benchmark (16 cases)`;
  - subsets go to `maintidoc-eval · targeted subsets (NOT comparable to full)`, with the run name `<run> [TARGETED n/16]` and a note saying it is not comparable.
  - Compare pass rates only inside the full-benchmark experiment.
- **Idempotent imports:** identity = source run ID + SHA-256 fingerprint of the sanitized payload.
  - Same source again → “déjà importé … rien créé”.
  - Changed source → a **new** run `… rev N`. The older one is kept and tagged `source.superseded_by_fingerprint`.
  - Runs without `results.json` (the `probe-*` folders) are skipped.

## Backup and restore
```powershell
# Backup (hot, ideally with no question or upload in progress):
docker compose exec backend python docker/backup.py          # → .\docker-backups\<timestamp>\
# Restore:
docker compose stop backend frontend
docker compose run --rm backend python docker/restore.py /backups/<timestamp>                 # verify only
docker compose run --rm backend python docker/restore.py /backups/<timestamp> --confirm --replace-existing
docker compose up -d
```
- **Backup contents:** databases via the SQLite backup API (integrity-checked), `documents.tar.gz`, one Qdrant snapshot per collection (removed from the server after download), and `manifest.json` with SHA-256 hashes.
- **Restore safety:**
  - the manifest hashes are verified first;
  - existing data is moved to `/app/data/.pre-restore-<timestamp>/`, never deleted;
  - restored collections replace the collections of the same name;
  - the point counts are checked.
- Backups contain password hashes. Keep `docker-backups\` private (it is git-ignored).
- **Operational log (Task 7.2):**
  - the same backup also writes `ops_logs.tar.gz` when `/app/ops` holds files;
  - `restore.py` puts it back only if the current ops log is empty; otherwise it keeps the current log and says so;
  - backups taken before 7.2 have no ops log, and the restore works the same way.

### Tracking data (MLflow volume)
```powershell
# Backup (MLflow may stay running): consistent SQLite copy + artifacts archive + SHA-256 manifest
docker compose --profile tracking run --rm --no-deps --entrypoint python mlflow docker/backup_tracking.py backup
#   → .\docker-backups\tracking-<timestamp>\{mlflow.db, artifacts.tar.gz, manifest.json}
# Restore (MLflow stopped):
docker compose --profile tracking stop mlflow
docker compose --profile tracking run --rm --no-deps --entrypoint python mlflow docker/backup_tracking.py restore /backups/tracking-<timestamp>            # verify only
docker compose --profile tracking run --rm --no-deps --entrypoint python mlflow docker/backup_tracking.py restore /backups/tracking-<timestamp> --confirm
docker compose --profile tracking up -d mlflow
```
- **Restore safety:** hashes are verified first, and the current `mlflow.db` and `artifacts` are moved to `/mlflow/.pre-restore-<timestamp>/`, never deleted.
- **Rebuilding instead:** the tracking data can also be rebuilt from scratch by re-running `mlflow-import`, because the source results in `.\eval\task_6_1` are the reference.

## Resources (measured on this laptop)
| Item | Value |
|---|---|
| Images | backend `maintidoc-backend:9.1` 2.66 GB and frontend `maintidoc-frontend:9.1` 828 MB (Task 9.1: voice assistant, built from cache, only code layers changed), mlflow 1.34 GB (optional); backend 8.3/7.2/7.1 and frontend 7.2/7.1 images kept for rollback |
| MLflow (optional), idle after import | ~385 MiB (limit 768 MB); job runner disabled (`MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`), otherwise MLflow 3.18 starts 8 worker processes (~1.9 GB) and was OOM-killed |
| Ops log | ≤ ~6 MB on disk; window of 500 records in backend memory (negligible) |
| Volumes | models 3.75 GB, Qdrant 0.69 GB, data 8 MB |
| Memory, idle | backend ~200 MiB, Qdrant ~200 MiB, frontend ~50 MiB |
| Memory, after the first question (BGE-M3 + CLIP loaded) | backend ~1.25 GiB |
| Limits | backend 5 GB / 4 CPUs, Qdrant 1 GB, frontend 768 MB |

## Voice assistant (Task 9.1, 2026-12-13)

- **Where:** the "Assistant vocal" box at the top of the Streamlit page (http://127.0.0.1:8501), above the usual text question field. Typed questions, document selection, citations, clarifications and ticket approval are unchanged.
- **Dictation:** Streamlit `st.audio_input` (16 kHz WAV) → **Transcrire (envoi à Groq)** → `POST /voice/transcribe` (authenticated, `query` permission) → Groq `whisper-large-v3-turbo`, language `fr`, using the **backend** `GROQ_API_KEY`. Limits: 0.5–30 s, ≤ 1.5 MB, silent recordings refused. The audio stays in memory and is never written to disk or logged; the log keeps only the outcome and durations. The transcript is shown for editing; only **Envoyer** submits it through the normal `/query` path, once. No automatic retry. Transcription calls are separate from the 3-call generation budget.
- **Reading aloud:** the browser's own `speechSynthesis` reads the displayed answer or clarification (source IDs removed, wording unchanged) with a French system voice. There are **Écouter** and **Arrêter** buttons, plus a voice selector when there are several voices. Reading stops when the answer changes or on logout. If the browser has no French voice, the button is disabled and a message says so.
- **No key or model in the frontend:** `voice_ui.py` only builds the SVG/CSS/JS character; model text is passed as escaped JSON and rendered with `textContent`.
- **Rollback:** set the images back to `maintidoc-backend:8.3` and `maintidoc-frontend:7.2` in `docker-compose.yml` (copy in `backup/task_9_1_before/`), then `docker compose up -d --no-deps backend frontend`. No data migration is involved. Pre-9.1 backup: `docker-backups/20261213T211235Z` (verified).

## Documents (Task 8.3, 2026-12-13)
| document_id | File | Pages | Text / image vectors | Access |
|---|---|---|---|---|
| `SAN-MAN-001` | Manuel_Maintenance_SAN_Projet_Integrateur.pdf | 9 | 18 / 6 | reader, technician (unchanged) |
| `TEST-INJECTION-001` | injection_test.pdf | 1 | 1 / 0 | admin only (unchanged) |
| `LS-4850-FR` | 4850i_fr.pdf (Leroy-Somer motors) | 56 | 103 / 9 | admin only (no policy yet) |
| `KSB-ETANORM-FR` | Notice-de-service-Etanorm.pdf (KSB pumps) | 90 (88–89 blank) | 189 / 2 | admin only (no policy yet) |

- All four use ingest configuration `441c205079c8a7c5` (two-column extraction of Task 8.1b). SAN and TEST-INJECTION were reingested from their own stored PDFs: same versions, same counts.
- **Granting access** to the manuals: as admin in Streamlit, Administration > document policies, or `PUT /admin/document-policies/{document_id}`.
- **Ingesting a PDF by CLI** (the file name is recorded as provenance, so copy it under its real name):
  ```powershell
  docker compose cp <file.pdf> backend:/tmp/reingest/<file.pdf>
  docker compose exec -e HF_HUB_OFFLINE=1 backend python ingest.py --pdf /tmp/reingest/<file.pdf> --document-id <ID>
  ```
- **Experimental model:** `maintidoc-qwen3-pilot` (see `finetuning/ollama/README.md`). It is chosen per question in the "Modèle Ollama" field; the default stays `qwen3:1.7b`.
- **Checks:** `docker/test/inspect_state.py` (read-only snapshot) and `docker/test/check_task_8_3.py` (search, provenance, access, one answer per manual).

## Known limitations
- **Answer quality:** the known answer-quality failures remain (`task_6_4_report.md`):
  - KR-05 abstains although the approval evidence was sent;
  - KR-07 and KR-08 not re-verified live on 6.4;
  - the Groq free-tier quota limits second rounds.
- **Not tested in Docker:** answer quality and live Groq generation (`task_7_1_report.md`).
- **Ollama:** Task 8.3 ran two questions through the full workflow from the container to the host's Ollama (`qwen3:1.7b`), about 2 minutes each on this laptop.
- **Monitoring (Task 7.2):**
  - tokens cover the final generation round only;
  - the window is bounded and there are no alerts, dashboards or history beyond the kept files;
  - degraded/failed metrics were verified with **mocked** generation only.
- **MLflow:** the real evaluation runs have been imported only in a dry run against the working data. The full import, its idempotency and the backup/restore were verified on an isolated copy. Run the import commands above when you start MLflow.
- **Still pending:** final live validation. The two real manuals are ingested (Task 8.3) but are admin-only until a policy is set.
- **Laptop memory:** with ~1 GB free in Windows, keep MLflow stopped unless needed, and stop `backend frontend` before heavy test runs.
