# Findly — The Lost & Found Detective

**Lost Something? Let AI Find It.** Findly is a campus lost-and-found application that connects lost reports with found submissions using explainable matching, private ownership questions, and an accountable recovery workflow.

## Overview

Campus services often reconcile lost and found property by hand. Findly gives students, staff, and administrators a shared reporting workspace. A coordinated set of eight specialist services compares compatible reports, records why a pair was suggested, sends private in-app alerts, and routes ownership claims to a human reviewer.

Scores rank candidates. They never establish ownership or release an item automatically.

## Features

- Responsive workspace with dashboard metrics, category chart, report search, and match recommendations.
- Student and staff registration, sign-in, signed session tokens, administrator role checks, and demo accounts.
- Lost and found reporting, private distinguishing details, optional image uploads, report status updates, and archive controls.
- Explainable weighted scoring for image features, semantic or keyword description similarity, category, color, location, and time.
- Eight structured agent results with status, progress, output, and execution history.
- Private ownership questions. Answers are stored as keyed digests; claimants do not receive a correct/incorrect response.
- Administrator claim review, disputes/follow-up, role management, audit history, notifications, and recovery status tracking.
- SQLite local database, PostgreSQL production URL, Alembic migration baseline, Docker image, and Cloud Run guidance.
- Demo data and deterministic matching work without paid AI services. Demo-generated signals are labelled.

## Technology stack

| Area | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS, Lucide React, Recharts |
| API | Python, FastAPI, Pydantic, SQLAlchemy |
| Database | SQLite in development; PostgreSQL with psycopg in production |
| AI | Optional OpenAI vision analysis and embeddings; explainable local scorer and demo fallback |
| Deployment | Docker, Google Cloud Run, Google Cloud Storage |

## Architecture

```text
Browser (React/Vite)
   │ bearer session + JSON / multipart
   ▼
FastAPI ── authentication / RBAC / validation / rate limit
   ├── SQLAlchemy ── SQLite (local) or PostgreSQL
   ├── Matching orchestrator ── 8 structured agents
   ├── Optional OpenAI vision + embedding services (backend only)
   └── Local image storage (development) or private Cloud Storage (production)
```

The `items` table uses a `report_type` discriminator (`lost` or `found`) so both report forms share validated fields. `item_images`, `matches`, `agent_runs`, `verification_questions`, `verification_responses`, `notifications`, `recovery_records`, and `audit_logs` hold supporting data. All tables are indexed on their common lookup and ownership fields.

## Multi-agent workflow

1. **Image Intelligence** extracts visible features only when a vision model is configured. Otherwise it returns `unavailable`; it does not invent an image description.
2. **Description Analysis** compares embeddings when configured. The no-key demo uses labeled word overlap.
3. **Location Intelligence** compares campus place names.
4. **Time Analysis** scores timestamp proximity.
5. **Match Decision** combines available weighted signals and stores the factor breakdown.
6. **Ownership Verification** presents the found report's private question to the lost-report owner and stores a keyed digest of the submitted response.
7. **Notification** creates in-app alerts for possible candidates and review updates.
8. **Recovery Coordination** records verified, collection-scheduled, and recovered transitions with the responsible administrator.

Default scoring weights are image 30%, description 20%, category 15%, color 5%, location 15%, and time 15%. If image or semantic evidence is unavailable, the remaining signals are normalized to 100%. High potential is 85–100, possible is 60–84, and low confidence is below 60. These cutoffs are recommendations only.

## Database structure

- `users`: campus identity, role, salted password digest, and creation time.
- `items`: lost/found reports, status, approximate location/time, private distinctions, and AI feature fields.
- `item_images`: private local or Cloud Storage object reference, validated media type, and size.
- `matches`: unique lost/found pair, score, factors, and verification/recovery status.
- `agent_runs`: structured status and output per specialist and candidate.
- `verification_questions` / `verification_responses`: private question and keyed answer digests; never returned to claimants.
- `notifications`: per-user read state and in-app message history.
- `recovery_records`: status transitions and responsible staff member.
- `audit_logs`: actor, action, entity, and timestamp for privileged or workflow events.

## Demo accounts

Demo mode seeds six clearly labelled sample reports and two matches on first startup.

| Role | Email | Password |
| --- | --- | --- |
| Student | `demo@campus.test` | `Demo1234!` |
| Administrator | `admin@campus.test` | `Admin1234!` |
| Campus staff | `staff@campus.test` | `Staff1234!` |

The demo includes a student ID, laptop, notebook, found ID, found device, and backpack. The sample private answers are `star sticker` for the ID card and `moon` for the laptop. These credentials and records are for local demonstration only; turn off demo mode and replace secrets before deployment.

## Installation and local development

Requirements: Node.js 22+, npm, Python 3.11+, and (optionally) Docker.

1. Copy `.env.example` to `.env` and replace `SECRET_KEY` with a long random value.
2. Install backend and frontend packages:

   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   npm --prefix frontend install
   ```

3. Start the API and client in separate terminals:

   ```powershell
   uvicorn app.main:app --app-dir backend --reload --port 8000
   npm --prefix frontend run dev
   ```

4. Visit <http://localhost:5173>. The Vite dev server proxies `/api` and `/uploads` to the local API. API docs are at <http://localhost:8000/docs>; health is at `/api/health`.

Development uses `sqlite:///./lost_found.db`. Set `DATABASE_URL` to a PostgreSQL SQLAlchemy URL for production. The development API creates tables on startup; migrations are also available with `alembic upgrade head` from the repository root.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `APP_ENV` | `development` enables local table creation; use `production` with migrations in Cloud Run. |
| `SECRET_KEY` | Signs bearer sessions and keyed verification-answer digests. Keep in Secret Manager. |
| `DATABASE_URL` | SQLAlchemy URL; SQLite locally or `postgresql+psycopg://...` for PostgreSQL. |
| `DEMO_MODE` | Seeds sample users and reports on an empty local database. Set `false` in production. |
| `OPENAI_API_KEY` | Optional backend-only vision and embedding access. Leave blank for deterministic demo behavior. |
| `OPENAI_MODEL` | Vision model name (default `gpt-4o-mini`). |
| `OPENAI_EMBEDDING_MODEL` | Text embedding model (default `text-embedding-3-small`). |
| `GOOGLE_CLOUD_STORAGE_BUCKET` | Private bucket used for durable Cloud Run uploads. Leave blank for local `uploads/`. |
| `MAX_UPLOAD_MB` | Image size limit (default 8 MB). Only JPEG, PNG, and WebP signatures are accepted. |
| `FRONTEND_ORIGIN` | Permitted browser origin for API CORS. |
| `VITE_API_URL` | Optional frontend API origin when client and API are hosted separately. |
| `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_PASSWORD`, `BOOTSTRAP_ADMIN_NAME` | One-time first administrator bootstrap for an empty production database. Remove the password secret after first startup. |

When `OPENAI_API_KEY` is set, report text and uploaded images are sent from the backend to the configured OpenAI API for embeddings or visible-feature analysis. Do not configure it without an appropriate data policy and notice. No API key is required for the hackathon demo.

## Testing

From the repository root, install `requirements.txt`, then run:

```powershell
pytest backend/tests -q
npm --prefix frontend run build
```

Tests cover authentication and owner scoping, report creation, upload validation, weighted scoring, eight-agent output, private claim handling, administrator review, notifications, recovery, and audit access.

## Docker

Build the frontend and API together:

```powershell
docker build -t findly:local .
docker run --rm -p 8080:8080 --env-file .env findly:local
```

The image serves the built React application and API from one FastAPI container and binds to `$PORT` (default 8080). Run migrations before the app starts when `APP_ENV=production`:

```powershell
alembic upgrade head
```

## Google Cloud Run deployment

1. Create a PostgreSQL database (Cloud SQL is suitable), a private Cloud Storage bucket, and a Secret Manager entry for `SECRET_KEY` and any AI credential.
2. Grant the Cloud Run service account database connectivity and object create/read access to the bucket. Use its attached identity; do not ship service-account JSON keys.
3. Build and submit the image, then run `alembic upgrade head` from a migration job or a controlled deployment environment against the production `DATABASE_URL`.
4. For the first start only, provide a 12+ character administrator bootstrap password and email through Secret Manager. Remove the bootstrap password secret after the account is created.
5. Deploy the image with `APP_ENV=production`, `DEMO_MODE=false`, `DATABASE_URL`, `GOOGLE_CLOUD_STORAGE_BUCKET`, `FRONTEND_ORIGIN`, and secrets injected from Secret Manager.
6. Configure Cloud SQL connectivity for the service and migration job. Cloud Run supplies `PORT`; the container binds to it. Health check: `GET /api/health`.

Example image build and deploy commands (replace project-specific values):

```powershell
gcloud builds submit --tag REGION-docker.pkg.dev/PROJECT/findly/app:latest
gcloud run deploy findly --image REGION-docker.pkg.dev/PROJECT/findly/app:latest --region REGION --allow-unauthenticated --add-cloudsql-instances INSTANCE_CONNECTION_NAME --set-env-vars APP_ENV=production,DEMO_MODE=false,GOOGLE_CLOUD_STORAGE_BUCKET=BUCKET,FRONTEND_ORIGIN=https://YOUR-SERVICE.run.app --set-secrets SECRET_KEY=SECRET_NAME:latest,DATABASE_URL=DATABASE_URL_SECRET:latest,BOOTSTRAP_ADMIN_EMAIL=BOOTSTRAP_ADMIN_EMAIL_SECRET:latest,BOOTSTRAP_ADMIN_PASSWORD=BOOTSTRAP_ADMIN_PASSWORD_SECRET:latest
```

Cloud Run's writable container filesystem is temporary. Configure the bucket for uploads; local upload storage is only for development. Email delivery is not configured; notifications are in-app.

## GitHub submission

The repository is initialized on a single `main` branch. Before publishing, create a public empty GitHub repository and add its remote:

```powershell
git remote add origin https://github.com/YOUR_ACCOUNT/findly.git
git push -u origin main
```

The source repository excludes `.env`, dependency folders, databases, uploads, build output, and temporary files. Check repository size before submitting:

```powershell
git count-objects -vH
git ls-files
```

Keep the GitHub repo below 10 MB and do not push API keys or real student data. Only `main` should exist for the challenge.

## Screenshots

The landing page, signed-in dashboard, item reporting, matching, agent monitor, recovery tracker, and admin workspace are available when the app is running. No screenshot assets were provided in the starter workspace.

## Future enhancements

- Email delivery, institution SSO, and verified campus-domain onboarding.
- Visual pairwise image embeddings and stronger geospatial campus maps.
- PostgreSQL migration automation and object retention policies.
- Dispute evidence attachments and reviewer assignment queues.
- Accessibility review with campus assistive-technology users.

## Known limitations

- The demo text fallback is word overlap, not an LLM; image analysis is unavailable without a configured model.
- Agent coordination is synchronous and in-process, with results persisted for monitoring. A queue is a future scale step.
- Rate limiting is per process and IP, not shared across Cloud Run instances.
- Email is not sent; all alerts are in-app.
- Demo mode is intended only for local use. Use production secrets, migrations, PostgreSQL, and Cloud Storage before handling real reports.
