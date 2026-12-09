# Implementation plan

1. [x] Inspect repository and select architecture. The workspace was empty; use a React/Vite client with a FastAPI API and SQLAlchemy persistence.
2. [x] Build the responsive dashboard and report, item, match, verification, notification, and agent views.
3. [x] Implement authentication, item reporting, image storage, matching, agent orchestration, verification, audit, and recovery APIs.
4. [x] Add SQLite development setup and PostgreSQL production configuration, demo seed data, and environment examples.
5. [x] Add focused backend tests and build the frontend. Backend execution remains unverified because Python is not installed in this environment.
6. [x] Prepare Docker and Cloud Run deployment instructions and a single-branch GitHub submission setup.

## Architecture decisions

- Local demo accounts and seeded records make the workflow demonstrable without paid AI services.
- Passwords are hashed and session tokens are signed with a deployment secret.
- When a vision API is not configured, image-derived evidence is marked unavailable and excluded from scores; no synthetic image analysis is shown.
- Match scores rank candidates only. A claim still requires private-answer review by an administrator.
- Uploads use local storage for development and a configured Google Cloud Storage bucket for durable Cloud Run storage.
