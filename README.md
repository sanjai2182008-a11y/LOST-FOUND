# LOCATO — AI-Powered Lost & Found Network

LOCATO is the existing React/Vite and FastAPI application for shared lost and found reports, local photo matching, location discovery, private ownership checks, and staff-reviewed handovers. Existing SQLite records remain in place; local relative SQLite URLs now resolve to `backend/lost_found.db` regardless of the API launch directory.

## Current functionality

- Anonymous visitors can browse a paginated public feed and the public OpenStreetMap/Leaflet map. Registration is required to publish reports, claim items, and manage an account.
- Public/private report visibility is enforced by report, map, and image endpoints. Public responses omit contact details, private ownership answers, storage locations, exact coordinates, and address-like free text. Public markers are intentionally approximate.
- Members receive a permanent LOCATO ID. Browser sessions use an HttpOnly cookie; bearer tokens remain supported for API clients and existing local sessions.
- Lost and found reports support up to five JPEG, PNG, or WebP photos, device camera capture, validated uploads, dates, location labels, optional coordinates, and visibility choices.
- Two-way candidate matching uses local Apache-2.0 MobileNetV3-Small image embeddings, with explainable visual, text, category, colour, location, date, and distance factors. Scores rank candidates; they do not establish ownership.
- Matches at 95% or above create high-priority in-app alerts for both report owners. Unchanged scores do not send repeated alerts; materially improved ranks can send a new alert.
- Finders can confirm availability. Claim answers are stored as keyed digests and reviewed by administrators; verified return requires a one-time expiring handover QR.
- The map supports public landmark/address search, report filters, date filters, approximate pins, and owner-only nearby found suggestions. GPS is opt-in in report forms.
- Authenticated clients receive database-backed WebSocket change signals and refresh through polling if the socket disconnects. Anonymous feed browsing refreshes periodically.
- Production builds include an installable web manifest and an offline application shell. Reporting, maps, matching, and notifications still need a connection.

## Technology

| Area | Technology |
| --- | --- |
| Frontend | React, TypeScript, Vite, Leaflet / React Leaflet |
| API | Python, FastAPI, SQLAlchemy, Pydantic |
| Database | SQLite locally; PostgreSQL expected in production |
| Photo model | MobileNetV3-Small ONNX embeddings, CPU inference; no paid AI API |
| Image storage | Local `backend/uploads` in development; private Cloud Storage bucket in production |
| Deployment | Docker image serves the frontend and API from one origin; Alembic migrations run once as a release step before rollout |

## Matching method

The weighted score uses image 27%, description 18%, category 15%, colour 5%, place-name overlap 10%, date 13%, and geographical distance 12%. Unavailable signals are excluded and remaining weights are normalized. The model compares general visual features; it cannot prove that two photographs show the same physical object. A 95% threshold is used only to raise alert priority.

## Local development

Requirements: Python 3.11+, Node.js 22+, and npm. Install dependencies if needed:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
npm --prefix frontend install
```

Apply migrations and start the API in one terminal:

```powershell
cd backend
..\.venv\Scripts\python.exe -m alembic -c ..lembic.ini upgrade head
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Start the frontend in another terminal:

```powershell
cd frontend
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). API health and docs are at [http://localhost:8000/api/health](http://localhost:8000/api/health) and [http://localhost:8000/docs](http://localhost:8000/docs). The frontend development server proxies `/api` requests to port 8000.

The default local SQLite URL `sqlite:///./lost_found.db` is anchored to the backend directory. Do not delete or replace `lost_found.db`; schema updates use Alembic. A pre-migration backup is also saved outside the project by the LOCATO production-readiness migration work.

## Configuration and deployment

Copy `.env.example` to `backend/.env` for local configuration. Production requires all of the following before startup:

- `APP_ENV=production`, a strong random `SECRET_KEY`, and `DEMO_MODE=false`.
- A persistent PostgreSQL `DATABASE_URL` and a private persistent `GOOGLE_CLOUD_STORAGE_BUCKET`.
- `FRONTEND_ORIGIN` set to the deployed HTTPS origin; use `ADDITIONAL_FRONTEND_ORIGINS` only for explicitly trusted extra origins.
- A one-time bootstrap administrator email and a 12+ character password for a new database. Remove the bootstrap password after account creation.
- HTTPS at the public edge. The production cookie is HttpOnly, Secure, and SameSite=None for explicitly allowed cross-origin frontends.

Build the combined image after providing the production secrets and storage/database configuration for the release environment:

```powershell
docker build -t locato:local .
```

Run the migration once from a release job against the same persistent database before deploying or scaling application replicas, then start the container; it binds to `$PORT` (default 8080):

```powershell
docker run --rm --env-file .env --entrypoint alembic locato:local -c /app/alembic.ini upgrade head
docker run --rm -p 8080:8080 --env-file .env locato:local
```

For a separate frontend host, build with `--build-arg VITE_API_URL=https://YOUR-API-HOST`; configure the API's `FRONTEND_ORIGIN` to that exact HTTPS origin. The public URL is the URL issued by the selected hosting provider after deployment. No hosting credentials are configured in this workspace, so no public deployment URL is available yet.

## Known production gaps

This workspace is configured for deployment but is not certified production-ready. Direct in-app messaging, email delivery, Web Push, daily digest scheduling, and a durable external job queue are not configured. Matching runs asynchronously in the application process, so a process restart can delay a queued recalculation; administrators can trigger a rescore, and reports remain stored. The fallback rate limiter is per process and should be paired with a shared gateway or distributed limiter when scaling multiple instances. Configure and verify scheduled PostgreSQL backups and restore drills with the chosen hosting provider. Public Nominatim search and OpenStreetMap tiles are best-effort external services. Native Android and iOS apps are not part of this project.

## Quality checks

Run from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
npm --prefix frontend test
npm --prefix frontend run build
```
