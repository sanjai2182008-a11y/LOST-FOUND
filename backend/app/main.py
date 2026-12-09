import asyncio
import hashlib
import hmac
import json
import time
from collections import defaultdict, deque
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from .agents import AGENT_NAMES, run_agents, store_agent_runs
from .config import settings
from .database import Base, SessionLocal, engine, get_db
from .image_intelligence import analyze_image
from .matching import score_pair
from .models import AgentRun, AuditLog, Item, ItemImage, Match, Notification, RecoveryRecord, User, VerificationQuestion, VerificationResponse, now_utc
from .schemas import ClaimIn, ItemIn, ItemUpdate, LoginIn, RecoveryIn, RegisterIn, ReviewIn, RoleIn
from .security import admin_user, create_token, current_user, hash_password, verify_password
from .storage import store_image


app = FastAPI(title="The Lost & Found Detective API", version="1.0.0", description="Campus lost-and-found reporting, explainable matching, verification, and recovery.")
app.add_middleware(CORSMiddleware, allow_origins=[settings.frontend_origin, "http://localhost:5173"], allow_credentials=True, allow_methods=["GET", "POST", "PATCH", "PUT", "OPTIONS"], allow_headers=["Authorization", "Content-Type"])
Path("uploads").mkdir(exist_ok=True)

_requests: dict[str, deque] = defaultdict(deque)


@app.middleware("http")
async def simple_rate_limit(request: Request, call_next):
    bucket = _requests[request.client.host if request.client else "unknown"]
    now = time.time()
    while bucket and bucket[0] < now - 60:
        bucket.popleft()
    if len(bucket) >= 240:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=429, content={"detail": "Request limit reached. Try again shortly."})
    bucket.append(now)
    return await call_next(request)


def answer_digest(answer: str) -> str:
    normalized = " ".join(answer.casefold().split())
    return hmac.new(settings.secret_key.encode(), normalized.encode(), hashlib.sha256).hexdigest()


def audit(db: Session, actor: int | None, action: str, entity_type: str, entity_id: int | None, details: str = ""):
    db.add(AuditLog(actor_id=actor, action=action, entity_type=entity_type, entity_id=entity_id, details=details[:1000]))


def public_user(user: User) -> dict:
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role}


def public_item(item: Item, include_owner: bool = False) -> dict:
    image_url = item.image_url
    value = {"id": item.id, "report_type": item.report_type, "name": item.name, "category": item.category, "description": item.description,
             "color": item.color, "occurred_at": item.occurred_at.isoformat(), "location": item.location,
             "status": item.status, "image_url": image_url, "demo_record": item.demo_record, "created_at": item.created_at.isoformat()}
    if include_owner and item.owner:
        value["owner_name"] = item.owner.name
    return value


def public_match(match: Match, include_question: bool = False, db: Session | None = None, viewer_id: int | None = None) -> dict:
    value = {"id": match.id, "score": match.score, "status": match.status, "factors": json.loads(match.factors_json),
             "lost_item": public_item(match.lost_item, True), "found_item": public_item(match.found_item, True), "created_at": match.created_at.isoformat(), "can_claim": viewer_id == match.lost_item.user_id}
    if include_question and db:
        question = db.scalar(select(VerificationQuestion).where(VerificationQuestion.item_id == match.found_item_id))
        value["verification_question"] = {"id": question.id, "question": question.question} if question else None
    return value


def item_for_user(db: Session, item_id: int, user: User) -> Item:
    item = db.get(Item, item_id)
    if not item:
        raise HTTPException(404, "Report not found")
    if item.user_id != user.id and user.role != "administrator":
        raise HTTPException(403, "You cannot access this report")
    return item


def recalculate_matches(db: Session):
    lost_items = db.scalars(select(Item).where(Item.report_type == "lost", Item.status.in_(["reported", "matching"]))).all()
    found_items = db.scalars(select(Item).where(Item.report_type == "found", Item.status.in_(["reported", "matching"]))).all()
    for lost in lost_items:
        for found in found_items:
            factors = score_pair(lost, found)
            existing = db.scalar(select(Match).where(Match.lost_item_id == lost.id, Match.found_item_id == found.id))
            if factors["score"] < 34:
                if existing and existing.status in {"potential", "disputed"}:
                    existing.score = factors["score"]
                    existing.factors_json = json.dumps(factors)
                    store_agent_runs(db, run_agents(lost, found, existing), existing.id)
                continue
            if existing:
                # Preserve reviewed/recovery states; refresh only the recommendation.
                existing.score = factors["score"]
                existing.factors_json = json.dumps(factors)
                if existing.status in {"potential", "disputed"}:
                    store_agent_runs(db, run_agents(lost, found, existing), existing.id)
                continue
            match = Match(lost_item_id=lost.id, found_item_id=found.id, score=factors["score"], factors_json=json.dumps(factors), status="potential")
            db.add(match)
            db.flush()
            runs = run_agents(lost, found, match)
            store_agent_runs(db, runs, match.id)
            for owner_id in {lost.user_id, found.user_id}:
                if factors["score"] >= 60:
                    db.add(Notification(user_id=owner_id, title="A possible item match was found", message=f"{lost.name} and {found.name} have a {factors['score']}% recommendation score. Review the details and verify ownership privately.", item_id=lost.id if owner_id == lost.user_id else found.id))
            if factors["score"] >= 60:
                lost.status = "matching"
                found.status = "matching"
    db.commit()


def seed_demo(db: Session):
    if db.scalar(select(func.count(User.id))) > 0:
        return
    demo = User(name="Avery Chen", email="demo@campus.test", password_hash=hash_password("Demo1234!"), role="student")
    admin = User(name="Morgan Patel", email="admin@campus.test", password_hash=hash_password("Admin1234!"), role="administrator")
    staff = User(name="Campus Services", email="staff@campus.test", password_hash=hash_password("Staff1234!"), role="staff")
    db.add_all([demo, admin, staff]); db.flush()
    base = datetime.now(timezone.utc)
    records = [
        Item(report_type="lost", name="Student ID card", category="ID card", description="Blue campus student ID with a silver lanyard. Last seen leaving the library.", color="Blue", occurred_at=base-timedelta(hours=19), location="North Library", distinguishing="Small star sticker on back", user_id=demo.id, demo_record=True),
        Item(report_type="found", name="Campus ID card", category="ID card", description="Blue student identification card attached to a silver lanyard, found by the library entrance.", color="Blue", occurred_at=base-timedelta(hours=17), location="North Library entrance", storage_location="Library service desk", user_id=staff.id, demo_record=True),
        Item(report_type="lost", name="Silver laptop", category="Electronics", description="Silver 13 inch laptop with a dark protective sleeve. Used in a machine learning class.", color="Silver", occurred_at=base-timedelta(days=1, hours=3), location="Engineering Hall", distinguishing="Tiny moon decal near the hinge", user_id=demo.id, demo_record=True),
        Item(report_type="found", name="Silver notebook computer", category="Laptop", description="Silver laptop in a charcoal sleeve, handed in after class in Engineering Hall.", color="Silver", occurred_at=base-timedelta(hours=21), location="Engineering Hall room 204", storage_location="Engineering reception", user_id=staff.id, demo_record=True),
        Item(report_type="lost", name="Green field notebook", category="Notebook", description="Olive green notebook with graph paper and handwritten biology notes.", color="Green", occurred_at=base-timedelta(days=2), location="Science courtyard", distinguishing="First page has a pressed leaf", user_id=demo.id, demo_record=True),
        Item(report_type="found", name="Navy backpack", category="Backpack", description="Navy backpack with a water bottle pocket, found by the student union.", color="Navy", occurred_at=base-timedelta(hours=6), location="Student union", storage_location="Campus services counter", user_id=staff.id, demo_record=True),
    ]
    db.add_all(records); db.flush()
    q1 = VerificationQuestion(item_id=records[1].id, question="What small mark is on the back of the card?", answer_hash=answer_digest("star sticker"))
    q2 = VerificationQuestion(item_id=records[3].id, question="What small decal is near the laptop hinge?", answer_hash=answer_digest("moon"))
    db.add_all([q1, q2])
    db.add(Notification(user_id=demo.id, title="Your reports are being watched", message="We will alert you here if a relevant found item is submitted."))
    audit(db, admin.id, "demo_seeded", "workspace", None, "Sample reports and accounts created")
    db.commit()
    recalculate_matches(db)


@app.on_event("startup")
def startup():
    if settings.app_env == "production":
        if len(settings.secret_key) < 32 or settings.secret_key == "dev-only-change-me" or settings.secret_key.startswith("replace-"):
            raise RuntimeError("Set a long random SECRET_KEY in production")
        if settings.database_url.startswith("sqlite"): raise RuntimeError("Use a persistent PostgreSQL DATABASE_URL in production")
        if settings.demo_mode: raise RuntimeError("DEMO_MODE must be false in production")
        if not settings.google_cloud_storage_bucket: raise RuntimeError("Set GOOGLE_CLOUD_STORAGE_BUCKET for persistent uploads")
    if settings.app_env == "development":
        Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        if settings.demo_mode:
            seed_demo(db)
        elif settings.app_env == "production" and not db.scalar(select(User.id).where(User.role == "administrator").limit(1)):
            if not settings.bootstrap_admin_email or not settings.bootstrap_admin_password or len(settings.bootstrap_admin_password) < 12:
                raise RuntimeError("A first administrator is required; set a one-time BOOTSTRAP_ADMIN_EMAIL and 12+ character BOOTSTRAP_ADMIN_PASSWORD")
            admin = User(name=settings.bootstrap_admin_name, email=settings.bootstrap_admin_email.lower(), password_hash=hash_password(settings.bootstrap_admin_password), role="administrator")
            db.add(admin); db.flush(); audit(db, admin.id, "bootstrap_admin_created", "user", admin.id); db.commit()


@app.get("/api/health")
def health():
    return {"status": "ok", "demo_mode": settings.demo_mode, "image_analysis": "configured" if settings.openai_api_key else "unavailable_without_model"}


@app.post("/api/auth/register")
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    email = payload.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "An account with this email already exists")
    user = User(name=payload.name.strip(), email=email, password_hash=hash_password(payload.password), role=payload.role)
    db.add(user); db.flush(); audit(db, user.id, "registered", "user", user.id); db.commit()
    return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}


@app.post("/api/auth/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == payload.email.lower()))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(401, "Email or password is incorrect")
    return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}


@app.get("/api/auth/me")
def me(user: User = Depends(current_user)):
    return public_user(user)


@app.get("/api/dashboard")
def dashboard(user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = []  # Aggregate campus activity; report owners and contact details remain private.
    def count_items(kind=None, status=None):
        query = select(func.count(Item.id)).where(*scope)
        if kind: query = query.where(Item.report_type == kind)
        if status: query = query.where(Item.status == status)
        return int(db.scalar(query) or 0)
    match_query = select(Match).join(Item, Match.lost_item_id == Item.id)
    if user.role != "administrator":
        match_query = match_query.where((Item.user_id == user.id) | (Match.found_item_id.in_(select(Item.id).where(Item.user_id == user.id))))
    matches = db.scalars(match_query.order_by(desc(Match.score)).limit(8)).all()
    category_rows = db.execute(select(Item.category, func.count(Item.id)).where(*scope).group_by(Item.category).order_by(desc(func.count(Item.id))).limit(6)).all()
    activity = db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(6)).all()
    start_day = datetime.now(timezone.utc).date() - timedelta(days=6)
    report_rows = db.scalars(select(Item.created_at).where(Item.created_at >= datetime.combine(start_day, datetime.min.time(), tzinfo=timezone.utc))).all()
    match_rows = db.scalars(select(Match.created_at).where(Match.created_at >= datetime.combine(start_day, datetime.min.time(), tzinfo=timezone.utc))).all()
    series = []
    for offset in range(7):
        day = start_day + timedelta(days=offset)
        series.append({"day": day.strftime("%a"), "reports": sum(1 for stamp in report_rows if (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).date() == day), "matches": sum(1 for stamp in match_rows if (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).date() == day)})
    return {"lost": count_items("lost"), "found": count_items("found"), "matches": db.scalar(select(func.count(Match.id))),
            "recovered": count_items(status="recovered"), "verification_pending": db.scalar(select(func.count(Match.id)).where(Match.status == "verification_pending")),
            "recovery_rate": round(count_items(status="recovered") / max(1, count_items()) * 100), "categories": [{"name": r[0], "count": r[1]} for r in category_rows],
            "activity_series": series,
            "matches_preview": [public_match(m, db=db, include_question=(m.lost_item.user_id == user.id or user.role == "administrator"), viewer_id=user.id) for m in matches],
            "recent_activity": [{"action": a.action, "entity_type": a.entity_type, "created_at": a.created_at.isoformat()} for a in activity], "agent_count": len(AGENT_NAMES)}


@app.get("/api/items")
def list_items(report_type: str | None = None, category: str | None = None, location: str | None = None, status: str | None = None, search: str | None = None,
               date_from: date | None = None, date_to: date | None = None,
               mine: bool = False, user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(Item).order_by(desc(Item.created_at))
    if report_type in {"lost", "found"}: query = query.where(Item.report_type == report_type)
    if category: query = query.where(Item.category == category)
    if location: query = query.where(Item.location.ilike(f"%{location}%"))
    if status: query = query.where(Item.status == status)
    if date_from: query = query.where(Item.occurred_at >= datetime.combine(date_from, dt_time.min, tzinfo=timezone.utc))
    if date_to: query = query.where(Item.occurred_at < datetime.combine(date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc))
    if mine: query = query.where(Item.user_id == user.id)
    items = db.scalars(query.limit(150)).all()
    if search:
        term = search.casefold()
        items = [x for x in items if term in f"{x.name} {x.category} {x.description} {x.location}".casefold()]
    return [{**public_item(item, True), "can_edit": user.role == "administrator" or item.user_id == user.id} for item in items]


@app.post("/api/items")
def create_item(payload: ItemIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if payload.report_type == "found" and (not payload.secret_question or not payload.secret_answer):
        raise HTTPException(422, "Found reports require a private ownership question and answer")
    item = Item(report_type=payload.report_type, name=payload.name.strip(), category=payload.category.strip(), description=payload.description.strip(), color=payload.color.strip(), occurred_at=payload.occurred_at,
                location=payload.location.strip(), distinguishing=payload.distinguishing.strip(), contact_preference=payload.contact_preference, storage_location=payload.storage_location.strip(), user_id=user.id)
    db.add(item); db.flush()
    from .semantic import embed_item_text
    vector = embed_item_text(item.name, item.category, item.description, item.color)
    item.text_embedding = json.dumps(vector) if vector else None
    if payload.report_type == "found":
        db.add(VerificationQuestion(item_id=item.id, question=payload.secret_question.strip(), answer_hash=answer_digest(payload.secret_answer)))
    audit(db, user.id, f"{payload.report_type}_reported", "item", item.id)
    db.commit(); db.refresh(item)
    recalculate_matches(db)
    return public_item(item, True)


@app.get("/api/items/{item_id}")
def get_item(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if not item: raise HTTPException(404, "Report not found")
    return {**public_item(item, True), "can_edit": user.role == "administrator" or item.user_id == user.id}


@app.patch("/api/items/{item_id}")
def update_item(item_id: int, payload: ItemUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = item_for_user(db, item_id, user)
    for key, value in payload.model_dump(exclude_unset=True).items():
        if value is None: continue
        setattr(item, key, value)
    item.updated_at = now_utc()
    if item.status == "archived":
        matches_for_item = db.scalars(select(Match).where((Match.lost_item_id == item.id) | (Match.found_item_id == item.id))).all()
        for linked_match in matches_for_item:
            linked_match.status = "archived"
    audit(db, user.id, "item_updated", "item", item.id)
    db.commit(); db.refresh(item)
    recalculate_matches(db)
    return public_item(item, True)


@app.post("/api/items/{item_id}/image")
async def upload_image(item_id: int, file: UploadFile = File(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = item_for_user(db, item_id, user)
    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    if file.content_type not in allowed:
        raise HTTPException(415, "Upload a JPEG, PNG, or WebP image")
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"Image must be smaller than {settings.max_upload_mb} MB")
    # Validate file signature as well as the client-provided MIME type.
    signatures = {"image/jpeg": data.startswith(b"\xff\xd8\xff"), "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"), "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
    if not signatures[file.content_type]: raise HTTPException(415, "Image content does not match its declared type")
    storage_url = store_image(data, allowed[file.content_type], file.content_type)
    item.image_url = f"/api/items/{item.id}/image"
    features = await asyncio.to_thread(analyze_image, data, file.content_type)
    item.image_features = json.dumps(features) if features else None
    db.add(ItemImage(item_id=item.id, storage_url=storage_url, mime_type=file.content_type, size_bytes=len(data)))
    audit(db, user.id, "image_uploaded", "item", item.id, "Vision analysis available" if features else "Vision analysis unavailable")
    db.commit(); db.refresh(item)
    return {"image_url": item.image_url, "analysis": features or {"status": "unavailable", "message": "Configure OPENAI_API_KEY to enable image analysis. No image description was fabricated."}}


@app.get("/api/items/{item_id}/image")
def view_image(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if not item: raise HTTPException(404, "Image not found")
    # Every image is private to authenticated campus members; no public static bucket path is returned.
    image = db.scalar(select(ItemImage).where(ItemImage.item_id == item.id).order_by(desc(ItemImage.created_at)))
    if not image: raise HTTPException(404, "Image not found")
    if image.storage_url.startswith("gs://"):
        try:
            from google.cloud import storage
            bucket_name, object_name = image.storage_url[5:].split("/", 1)
            blob = storage.Client().bucket(bucket_name).blob(object_name)
            return Response(content=blob.download_as_bytes(), media_type=image.mime_type, headers={"Cache-Control": "private, max-age=3600"})
        except Exception as exc:
            raise HTTPException(503, "Image storage is temporarily unavailable") from exc
    local_path = Path("uploads") / Path(image.storage_url).name
    if not local_path.exists(): raise HTTPException(404, "Image file is unavailable")
    return FileResponse(local_path, media_type=image.mime_type)


@app.get("/api/matches")
def list_matches(status: str | None = None, user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(Match).join(Item, Match.lost_item_id == Item.id).order_by(desc(Match.score))
    if user.role != "administrator": query = query.where((Item.user_id == user.id) | (Match.found_item_id.in_(select(Item.id).where(Item.user_id == user.id))))
    if status: query = query.where(Match.status == status)
    results = db.scalars(query.limit(100)).all()
    return [public_match(m, include_question=(m.lost_item.user_id == user.id or user.role in {"staff", "administrator"}), db=db, viewer_id=user.id) for m in results]


@app.post("/api/matches/recalculate")
def match_now(user: User = Depends(current_user), db: Session = Depends(get_db)):
    recalculate_matches(db)
    return {"status": "complete", "matches": len(db.scalars(select(Match)).all()), "message": "Candidates rescored. Recommendations do not establish ownership."}


@app.post("/api/matches/{match_id}/claim")
def submit_claim(match_id: int, payload: ClaimIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if match.lost_item.user_id != user.id: raise HTTPException(403, "Only the lost-report owner can claim this match")
    if match.status not in {"potential", "disputed"}: raise HTTPException(409, "This match is no longer open for claims")
    question = db.get(VerificationQuestion, payload.question_id)
    if not question or question.item_id != match.found_item_id: raise HTTPException(422, "Verification question does not belong to this found report")
    previous = db.scalar(select(VerificationResponse).where(VerificationResponse.match_id == match.id, VerificationResponse.claimant_id == user.id).order_by(desc(VerificationResponse.created_at)))
    if previous and (previous.reviewed_by is None or match.status not in {"disputed", "potential"}):
        raise HTTPException(409, "A claim is already awaiting review for this match")
    response = VerificationResponse(match_id=match.id, question_id=question.id, claimant_id=user.id, answer_hash=answer_digest(payload.answer), passed=hmac.compare_digest(answer_digest(payload.answer), question.answer_hash))
    db.add(response); match.status = "verification_pending"
    match.lost_item.status = "verification_pending"; match.found_item.status = "verification_pending"
    sample_pair = match.lost_item.demo_record and match.found_item.demo_record
    db.add(AgentRun(match_id=match.id, agent_name="Ownership Verification", status="waiting", progress=75, output=json.dumps({"message": "Private response submitted; administrator review pending."}), is_demo=sample_pair))
    db.add(Notification(user_id=match.found_item.user_id, title="A claim needs review", message=f"A claimant submitted an ownership response for {match.found_item.name}.", item_id=match.found_item_id))
    for admin_id in db.scalars(select(User.id).where(User.role == "administrator")):
        if admin_id not in {match.found_item.user_id, match.lost_item.user_id}:
            db.add(Notification(user_id=admin_id, title="Ownership claim needs review", message="A private response was submitted and is ready for administrator review.", item_id=match.found_item_id))
    audit(db, user.id, "claim_submitted", "match", match.id, "Answer hidden from claimant response")
    db.commit()
    return {"status": "submitted", "message": "Your response is private and awaiting administrator review. The result is not shown here."}


@app.post("/api/matches/{match_id}/review")
def review_claim(match_id: int, payload: ReviewIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if match.status != "verification_pending": raise HTTPException(409, "This match is not awaiting claim review")
    response = db.scalar(select(VerificationResponse).where(VerificationResponse.match_id == match_id).order_by(desc(VerificationResponse.created_at)))
    if not response: raise HTTPException(409, "No claim has been submitted")
    if payload.approve and not response.passed:
        raise HTTPException(422, "The submitted answer did not match.")
    response.reviewed_by = user.id
    match.status = "verified" if payload.approve else "disputed"
    for item in [match.lost_item, match.found_item]:
        item.status = "verified" if payload.approve else "reported"
        db.add(Notification(user_id=item.user_id, title="Ownership review updated", message="The administrator approved the ownership check." if payload.approve else "The administrator could not verify this claim. Contact campus services if you have more information.", item_id=item.id))
    sample_pair = match.lost_item.demo_record and match.found_item.demo_record
    db.add(AgentRun(match_id=match.id, agent_name="Ownership Verification", status="complete", progress=100, output=json.dumps({"message": "Administrator review recorded; private answer result is restricted."}), is_demo=sample_pair))
    db.add(AgentRun(match_id=match.id, agent_name="Recovery Coordination", status="active" if payload.approve else "waiting", progress=15 if payload.approve else 0, output=json.dumps({"message": "Ownership verified; collection can now be scheduled." if payload.approve else "Follow-up required before recovery."}), is_demo=sample_pair))
    db.add(RecoveryRecord(item_id=match.found_item_id, match_id=match.id, status=match.status, responsible_user_id=user.id, note=payload.note))
    audit(db, user.id, "claim_approved" if payload.approve else "claim_disputed", "match", match.id, payload.note)
    db.commit()
    return {"status": match.status, "answer_matched": response.passed, "message": "Review decision recorded."}


@app.post("/api/matches/{match_id}/recovery")
def update_recovery(match_id: int, payload: RecoveryIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if payload.status == "collection_scheduled" and match.status != "verified": raise HTTPException(409, "Ownership must be verified before scheduling collection")
    if payload.status == "recovered" and match.status != "collection_scheduled": raise HTTPException(409, "Collection must be scheduled before marking recovered")
    match.status = payload.status
    match.lost_item.status = payload.status; match.found_item.status = payload.status
    db.add(RecoveryRecord(item_id=match.found_item_id, match_id=match.id, status=payload.status, responsible_user_id=user.id, note=payload.note))
    sample_pair = match.lost_item.demo_record and match.found_item.demo_record
    db.add(AgentRun(match_id=match.id, agent_name="Recovery Coordination", status="complete" if payload.status == "recovered" else "active", progress=100 if payload.status == "recovered" else 70, output=json.dumps({"message": "Item marked recovered." if payload.status == "recovered" else "Collection is scheduled."}), is_demo=sample_pair))
    for owner_id in {match.lost_item.user_id, match.found_item.user_id}:
        db.add(Notification(user_id=owner_id, title="Recovery status updated", message=f"The item is now {payload.status.replace('_', ' ')}.", item_id=match.lost_item_id))
    audit(db, user.id, "recovery_status_changed", "match", match.id, payload.status)
    db.commit()
    return {"status": match.status}


@app.post("/api/admin/matches/{match_id}/request-follow-up")
def request_claim_follow_up(match_id: int, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if match.status != "disputed": raise HTTPException(409, "Only a disputed claim can be reopened")
    match.status = "potential"
    match.lost_item.status = "matching"; match.found_item.status = "matching"
    db.add(Notification(user_id=match.lost_item.user_id, title="More ownership details requested", message="Campus staff reviewed your claim and invited you to submit another private response.", item_id=match.lost_item_id))
    db.add(AgentRun(match_id=match.id, agent_name="Ownership Verification", status="active", progress=25, output=json.dumps({"message": "Claimant invited to submit another private response."}), is_demo=match.lost_item.demo_record and match.found_item.demo_record))
    audit(db, user.id, "claim_follow_up_requested", "match", match.id)
    db.commit()
    return {"status": "potential", "message": "The claimant can submit a new private response."}


@app.get("/api/agents")
def agents(user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(AgentRun).order_by(desc(AgentRun.created_at))
    if user.role != "administrator":
        user_match_ids = select(Match.id).where((Match.lost_item_id.in_(select(Item.id).where(Item.user_id == user.id))) | (Match.found_item_id.in_(select(Item.id).where(Item.user_id == user.id))))
        query = query.where(AgentRun.match_id.in_(user_match_ids))
    runs = db.scalars(query.limit(100)).all()
    return [{"id": run.id, "match_id": run.match_id, "agent_name": run.agent_name, "status": run.status, "progress": run.progress, "output": json.loads(run.output), "is_demo": run.is_demo, "created_at": run.created_at.isoformat()} for run in runs]


@app.get("/api/notifications")
def notifications(user: User = Depends(current_user), db: Session = Depends(get_db)):
    values = db.scalars(select(Notification).where(Notification.user_id == user.id).order_by(desc(Notification.created_at)).limit(100)).all()
    return [{"id": n.id, "title": n.title, "message": n.message, "read": n.read, "item_id": n.item_id, "created_at": n.created_at.isoformat()} for n in values]


@app.post("/api/notifications/{notification_id}/read")
def mark_read(notification_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    note = db.get(Notification, notification_id)
    if not note or note.user_id != user.id: raise HTTPException(404, "Notification not found")
    note.read = True; db.commit()
    return {"status": "read"}


@app.get("/api/admin/users")
def admin_users(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    return [{**public_user(u), "created_at": u.created_at.isoformat()} for u in db.scalars(select(User).order_by(desc(User.created_at)).limit(200)).all()]


@app.patch("/api/admin/users/{user_id}/role")
def update_user_role(user_id: int, payload: RoleIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    if user_id == user.id and payload.role != "administrator":
        raise HTTPException(409, "You cannot remove your own administrator role")
    target = db.get(User, user_id)
    if not target: raise HTTPException(404, "Account not found")
    previous = target.role
    target.role = payload.role
    audit(db, user.id, "user_role_changed", "user", target.id, f"{previous} -> {payload.role}")
    db.commit()
    return public_user(target)


@app.get("/api/admin/audit")
def admin_audit(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    logs = db.scalars(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(200)).all()
    return [{"id": x.id, "actor_id": x.actor_id, "action": x.action, "entity_type": x.entity_type, "entity_id": x.entity_id, "details": x.details, "created_at": x.created_at.isoformat()} for x in logs]


@app.get("/api/admin/overview")
def admin_overview(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {"users": db.scalar(select(func.count(User.id)),), "items": db.scalar(select(func.count(Item.id))), "matches": db.scalar(select(func.count(Match.id))),
            "claims_pending": db.scalar(select(func.count(Match.id)).where(Match.status == "verification_pending")), "disputes": db.scalar(select(func.count(Match.id)).where(Match.status == "disputed")),
            "recovered": db.scalar(select(func.count(Item.id)).where(Item.status == "recovered"))}


if Path("frontend_dist").exists():
    app.mount("/", StaticFiles(directory="frontend_dist", html=True), name="frontend")

