import asyncio
import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import time
import threading
from collections import defaultdict, deque
from datetime import date, datetime, time as dt_time, timedelta, timezone
from io import BytesIO
from pathlib import Path

import httpx

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from .agents import AGENT_NAMES, run_agents, store_agent_runs
from .config import allowed_frontend_origins, settings
from .database import Base, SessionLocal, engine, get_db
from .matching import distance_km, score_pair
from .image_embeddings import append_item_image, image_features, local_image_similarity, model_available, validate_image
from .models import AgentRun, AuditLog, AvailabilityConfirmation, DuplicateReport, FraudReport, HandoverCode, Item, ItemImage, Match, Notification, RecoveryRecord, User, VerificationQuestion, VerificationResponse, now_utc
from .schemas import AvailabilityIn, ClaimIn, FraudIn, FraudReviewIn, HandoverIn, ItemIn, ItemUpdate, LoginIn, RecoveryIn, RegisterIn, ReviewIn, RoleIn
from .security import admin_user, create_token, current_user, optional_current_user, hash_password, verify_password, decode_token
from .storage import store_image


app = FastAPI(title="LOCATO API", version="1.0.0", description="AI-powered public lost-and-found discovery, matching, verification, and recovery.")
app.add_middleware(CORSMiddleware, allow_origins=allowed_frontend_origins(), allow_credentials=True, allow_methods=["GET", "POST", "PATCH", "PUT", "OPTIONS"], allow_headers=["Authorization", "Content-Type"])
APP_ROOT = Path(__file__).resolve().parents[2]
UPLOADS_DIR = APP_ROOT / "uploads"
FRONTEND_DIST = APP_ROOT / "frontend_dist"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

_requests: dict[str, deque] = defaultdict(deque)
_geocode_cache: dict[str, list[dict]] = {}
_geocode_lock = threading.Lock()
_geocode_last_request = 0.0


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


def handover_digest(token_value: str) -> str:
    return hmac.new(settings.secret_key.encode(), token_value.encode(), hashlib.sha256).hexdigest()


def audit(db: Session, actor: int | None, action: str, entity_type: str, entity_id: int | None, details: str = ""):
    db.add(AuditLog(actor_id=actor, action=action, entity_type=entity_type, entity_id=entity_id, details=details[:1000]))


def public_user(user: User) -> dict:
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.role, "member_id": user.member_id}


_street_address = re.compile(r"\b\d+[A-Za-z]?\s+[\w.'-]+(?:\s+[\w.'-]+){0,4}\s+(?:street|st\.?|road|rd\.?|avenue|ave\.?|boulevard|blvd\.?|lane|ln\.?|drive|dr\.?|highway|hwy\.?|court|ct\.?|way)\b", re.I)
_private_unit = re.compile(r"\b(?:apartment|apt\.?|flat|unit|house|residence|home)\s*(?:#|no\.?\s*)?\d+\b", re.I)
_coordinate_text = re.compile(r"-?\d{1,2}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}")


def public_location(value: str) -> str:
    """Keep recognizable public landmarks while suppressing address-like text."""
    clean = " ".join((value or "").split())
    if (_street_address.search(clean) or _private_unit.search(clean) or _coordinate_text.search(clean)
            or clean.casefold() in {"home", "my home", "my house", "residence"}):
        return "Approximate area"
    return clean[:120]


def approximate_coordinates(item: Item) -> tuple[float, float] | None:
    """Return stable, visibly approximate map coordinates; never expose stored coordinates."""
    if item.hide_location_on_map or item.latitude is None or item.longitude is None:
        return None
    # Stable displacement keeps repeated views from triangulating an exact marker.
    cell_lat = round(item.latitude / .005) * .005
    cell_lon = round(item.longitude / .005) * .005
    digest = hashlib.sha256(f"locato-map-cell:{cell_lat:.3f}:{cell_lon:.3f}".encode()).digest()
    lat_offset = (int.from_bytes(digest[:2], "big") / 65535 - .5) * .008
    lon_offset = (int.from_bytes(digest[2:4], "big") / 65535 - .5) * .008 / max(.25, abs(math.cos(math.radians(cell_lat))))
    return (round(max(-90, min(90, cell_lat + lat_offset)), 4),
            round(max(-180, min(180, cell_lon + lon_offset)), 4))


def public_item(item: Item, include_owner: bool = False) -> dict:
    image_url = item.image_url
    value = {"id": item.id, "report_type": item.report_type, "name": item.name, "category": item.category, "description": item.description,
             "color": item.color, "occurred_at": item.occurred_at.isoformat(), "location": public_location(item.location),
             "location_available": item.latitude is not None and item.longitude is not None,
             "hide_location_on_map": item.hide_location_on_map,
             "status": item.status, "image_url": image_url,
              "images": [{"id": image.id, "url": f"/api/public/items/{item.id}/images/{image.id}" if item.visibility == "public" else f"/api/items/{item.id}/images/{image.id}"} for image in item.images],
             "demo_record": item.demo_record, "created_at": item.created_at.isoformat()}
    return value


def public_match(match: Match, include_question: bool = False, db: Session | None = None, viewer_id: int | None = None) -> dict:
    value = {"id": match.id, "score": match.score, "status": match.status, "factors": json.loads(match.factors_json),
             "lost_item": public_item(match.lost_item, True), "found_item": public_item(match.found_item, True), "created_at": match.created_at.isoformat(),
             "can_claim": viewer_id == match.lost_item.user_id, "can_confirm_availability": viewer_id == match.found_item.user_id}
    if include_question and db:
        question = db.scalar(select(VerificationQuestion).where(VerificationQuestion.item_id == match.found_item_id))
        value["verification_question"] = {"id": question.id, "question": question.question} if question else None
    if db:
        confirmation = db.scalar(select(AvailabilityConfirmation).where(AvailabilityConfirmation.match_id == match.id))
        value["availability_status"] = ("available" if confirmation.available else "unavailable") if confirmation else None
        value["finder_confirmed_available"] = bool(confirmation and confirmation.available)
    return value


def item_for_user(db: Session, item_id: int, user: User) -> Item:
    item = db.get(Item, item_id)
    if not item:
        raise HTTPException(404, "Report not found")
    if item.user_id != user.id and user.role != "administrator":
        raise HTTPException(403, "You cannot access this report")
    return item


def recalculate_matches(db: Session):
    lost_items = db.scalars(select(Item).where(Item.report_type == "lost", Item.visibility == "public", Item.status.in_(["reported", "matching"]))).all()
    found_items = db.scalars(select(Item).where(Item.report_type == "found", Item.visibility == "public", Item.status.in_(["reported", "matching"]))).all()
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
                old_score = existing.score
                existing.score = factors["score"]
                existing.factors_json = json.dumps(factors)
                if existing.status in {"potential", "disputed"}:
                    store_agent_runs(db, run_agents(lost, found, existing), existing.id)
                    crossed_high = old_score < 95 <= factors["score"]
                    newly_relevant = old_score < 60 <= factors["score"]
                    meaningfully_better = old_score >= 60 and factors["score"] >= old_score + 8
                    if crossed_high or newly_relevant or meaningfully_better:
                        for owner_id, item_id in ((lost.user_id, lost.id), (found.user_id, found.id)):
                            distance = factors.get("distance_km")
                            nearby = f" The reports are approximately {distance:g} km apart." if distance is not None and distance <= 25 else ""
                            high = factors["score"] >= 95
                            db.add(Notification(user_id=owner_id, title="High-priority potential match" if high else "A possible item match was found", message=f"{lost.name} and {found.name} have a {factors['score']}% recommendation score.{nearby} Review the suggestion and verify ownership privately.", item_id=item_id, priority="high" if high else "normal"))
                continue
            match = Match(lost_item_id=lost.id, found_item_id=found.id, score=factors["score"], factors_json=json.dumps(factors), status="potential")
            db.add(match)
            db.flush()
            runs = run_agents(lost, found, match)
            store_agent_runs(db, runs, match.id)
            for owner_id in {lost.user_id, found.user_id}:
                if factors["score"] >= 60:
                    distance = factors.get("distance_km")
                    nearby = f" The reports are approximately {distance:g} km apart." if distance is not None and distance <= 25 else ""
                    high = factors["score"] >= 95
                    db.add(Notification(user_id=owner_id, title="High-priority potential match" if high else "A possible item match was found", message=f"{lost.name} and {found.name} have a {factors['score']}% recommendation score.{nearby} Review the details and verify ownership privately.", item_id=lost.id if owner_id == lost.user_id else found.id, priority="high" if high else "normal"))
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
        if not settings.frontend_origin.startswith("https://"):
            raise RuntimeError("Set FRONTEND_ORIGIN to the public HTTPS frontend origin")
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
def health(db: Session = Depends(get_db)):
    try:
        db.execute(select(1))
    except Exception as exc:
        raise HTTPException(503, "Database is unavailable") from exc
    return {"status": "ok", "database": "ok", "demo_mode": settings.demo_mode, "image_analysis": "local_mobilenetv3" if model_available() else "unavailable", "paid_ai_api": False}


def _realtime_snapshot(db: Session, user_id: int) -> tuple[int, str, str, int, int]:
    count, max_id, updated = db.execute(select(func.count(Item.id), func.max(Item.id), func.max(Item.updated_at)).where(Item.visibility == "public", Item.status != "archived")).one()
    notification_id = db.scalar(select(func.max(Notification.id)).where(Notification.user_id == user_id)) or 0
    unread = db.scalar(select(func.count(Notification.id)).where(Notification.user_id == user_id, Notification.read.is_(False))) or 0
    stamp = updated.isoformat() if isinstance(updated, datetime) else str(updated or "")
    return int(count or 0), str(max_id or 0), stamp, int(notification_id), int(unread)


@app.websocket("/api/realtime")
async def realtime(websocket: WebSocket, db: Session = Depends(get_db)):
    origin = websocket.headers.get("origin")
    if origin and origin not in allowed_frontend_origins():
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        payload = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        claims = decode_token(str(payload.get("token", "")))
        user = db.get(User, int(claims["sub"]))
        if not user:
            await websocket.close(code=4401)
            return
    except (asyncio.TimeoutError, ValueError, TypeError, HTTPException):
        await websocket.close(code=4401)
        return
    except WebSocketDisconnect:
        return
    snapshot = _realtime_snapshot(db, user.id)
    await websocket.send_json({"type": "ready", "unread": snapshot[4]})
    try:
        while True:
            await asyncio.sleep(2)
            current = _realtime_snapshot(db, user.id)
            if current[:3] != snapshot[:3]:
                await websocket.send_json({"type": "reports_updated", "public_count": current[0]})
            if current[3:] != snapshot[3:]:
                await websocket.send_json({"type": "notifications_updated", "unread": current[4]})
            snapshot = current
    except WebSocketDisconnect:
        return


@app.get("/api/geocode")
def geocode(q: str = Query(min_length=3, max_length=120), user: User | None = Depends(optional_current_user)):
    """Explicit, cached address search through the free OpenStreetMap Nominatim service."""
    global _geocode_last_request
    key = " ".join(q.split()).casefold()
    with _geocode_lock:
        if key in _geocode_cache:
            return {"results": _geocode_cache[key], "attribution": "© OpenStreetMap contributors"}
        delay = 1.0 - (time.monotonic() - _geocode_last_request)
        if delay > 0:
            time.sleep(delay)
        _geocode_last_request = time.monotonic()
        try:
            response = httpx.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": q.strip(), "format": "jsonv2", "limit": 5},
                headers={"User-Agent": "LOCATO/1.0 (open-source lost-and-found map)"},
                timeout=8.0,
            )
            response.raise_for_status()
            raw = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, "Location search is temporarily unavailable. Select a point on the map or enter a place manually.") from exc
        results = []
        for result in raw[:5]:
            try:
                lat, lon = float(result["lat"]), float(result["lon"])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    continue
                results.append({"latitude": lat, "longitude": lon, "display_name": public_location(result.get("display_name", "Selected map location"))})
            except (KeyError, TypeError, ValueError):
                continue
        _geocode_cache[key] = results
        return {"results": results, "attribution": "© OpenStreetMap contributors"}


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


@app.get("/api/public/items")
def public_items(report_type: str | None = None, category: str | None = None, color: str | None = None,
                 location: str | None = None, search: str | None = None, date_from: date | None = None,
                 date_to: date | None = None, sort_by: str = "date_desc",
                 page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100),
                 db: Session = Depends(get_db)):
    """Anonymous-safe public feed. Account, owner, storage, and exact coordinate fields are never serialized."""
    if report_type not in {None, "lost", "found"}:
        raise HTTPException(422, "Report type must be lost or found")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Start date must be on or before end date")
    query = select(Item).where(Item.visibility == "public", Item.status != "archived")
    if report_type:
        query = query.where(Item.report_type == report_type)
    if category:
        query = query.where(Item.category.ilike(f"%{category.strip()}%"))
    if color:
        query = query.where(Item.color.ilike(f"%{color.strip()}%"))
    if location:
        query = query.where(Item.location.ilike(f"%{location.strip()}%"))
    if date_from:
        query = query.where(Item.occurred_at >= datetime.combine(date_from, dt_time.min, tzinfo=timezone.utc))
    if date_to:
        query = query.where(Item.occurred_at < datetime.combine(date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc))
    if search:
        term = search.strip()
        query = query.where((Item.name.ilike(f"%{term}%")) | (Item.category.ilike(f"%{term}%")) |
                            (Item.color.ilike(f"%{term}%")) | (Item.description.ilike(f"%{term}%")) |
                            (Item.location.ilike(f"%{term}%")))
    order = Item.occurred_at.asc() if sort_by == "date_asc" else Item.name.asc() if sort_by == "name" else desc(Item.occurred_at)
    total = int(db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
    rows = db.scalars(query.order_by(order).offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [public_item(item) for item in rows], "total": total, "page": page, "page_size": page_size,
            "pages": (total + page_size - 1) // page_size}


@app.get("/api/public/items/{item_id}")
def get_public_item(item_id: int, db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if not item or item.visibility != "public" or item.status == "archived":
        raise HTTPException(404, "Public report not found")
    return public_item(item)


@app.get("/api/public/items/{item_id}/images/{image_id}")
def view_public_item_image(item_id: int, image_id: int, db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    image = db.scalar(select(ItemImage).where(ItemImage.id == image_id, ItemImage.item_id == item_id))
    if not item or item.visibility != "public" or item.status == "archived" or not image:
        raise HTTPException(404, "Image not found")
    if image.storage_url.startswith("gs://"):
        try:
            from google.cloud import storage
            bucket_name, object_name = image.storage_url[5:].split("/", 1)
            blob = storage.Client().bucket(bucket_name).blob(object_name)
            return Response(content=blob.download_as_bytes(), media_type=image.mime_type,
                            headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})
        except Exception as exc:
            raise HTTPException(503, "Image storage is temporarily unavailable") from exc
    local_path = UPLOADS_DIR / Path(image.storage_url).name
    if not local_path.is_file():
        raise HTTPException(404, "Image file is unavailable")
    return FileResponse(local_path, media_type=image.mime_type,
                        headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})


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
def list_items(report_type: str | None = None, category: str | None = None, color: str | None = None, location: str | None = None, status: str | None = None, search: str | None = None,
               date_from: date | None = None, date_to: date | None = None, lost_date_from: date | None = None, lost_date_to: date | None = None,
               found_date_from: date | None = None, found_date_to: date | None = None, sort_by: str = "date_desc",
               mine: bool = False, user: User | None = Depends(optional_current_user), db: Session = Depends(get_db)):
    if mine and user is None:
        raise HTTPException(401, "Sign in required to view your reports")
    order = Item.name.asc() if sort_by == "name" else (Item.occurred_at.asc() if sort_by == "date_asc" else desc(Item.occurred_at) if sort_by == "date_desc" else desc(Item.created_at))
    query = select(Item).order_by(order)
    if user is None:
        query = query.where(Item.visibility == "public")
    elif user.role != "administrator":
        query = query.where((Item.visibility == "public") | (Item.user_id == user.id))
    if report_type in {"lost", "found"}: query = query.where(Item.report_type == report_type)
    if category: query = query.where(Item.category == category)
    if color: query = query.where(Item.color.ilike(f"%{color}%"))
    if location: query = query.where(Item.location.ilike(f"%{location}%"))
    if status: query = query.where(Item.status == status)
    if date_from: query = query.where(Item.occurred_at >= datetime.combine(date_from, dt_time.min, tzinfo=timezone.utc))
    if date_to: query = query.where(Item.occurred_at < datetime.combine(date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc))
    if lost_date_from: query = query.where((Item.report_type != "lost") | (Item.occurred_at >= datetime.combine(lost_date_from, dt_time.min, tzinfo=timezone.utc)))
    if lost_date_to: query = query.where((Item.report_type != "lost") | (Item.occurred_at < datetime.combine(lost_date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc)))
    if found_date_from: query = query.where((Item.report_type != "found") | (Item.occurred_at >= datetime.combine(found_date_from, dt_time.min, tzinfo=timezone.utc)))
    if found_date_to: query = query.where((Item.report_type != "found") | (Item.occurred_at < datetime.combine(found_date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc)))
    if mine and user: query = query.where(Item.user_id == user.id)
    items = db.scalars(query.limit(150)).all()
    if search:
        term = search.casefold()
        items = [x for x in items if term in f"{x.name} {x.category} {x.color} {x.description} {x.location}".casefold()]
    results = []
    for item in items:
        can_edit = bool(user and (user.role == "administrator" or item.user_id == user.id))
        value = {**public_item(item, True), "can_edit": can_edit}
        if can_edit:
            value["private_location"] = {"latitude": item.latitude, "longitude": item.longitude}
        results.append(value)
    return results


@app.get("/api/map/items")
def list_map_items(report_type: str | None = None, category: str | None = None, search: str | None = None,
                   date_from: date | None = None, date_to: date | None = None,
                   west: float | None = Query(default=None, ge=-180, le=180),
                   south: float | None = Query(default=None, ge=-90, le=90),
                   east: float | None = Query(default=None, ge=-180, le=180),
                   north: float | None = Query(default=None, ge=-90, le=90),
                    sort_by: str = "date_desc", user: User | None = Depends(optional_current_user), db: Session = Depends(get_db)):
    """Map results contain only privacy-blurred positions and sanitized labels."""
    if report_type not in {None, "lost", "found"}:
        raise HTTPException(422, "Report type must be lost or found")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Start date must be on or before end date")
    bounds = (west, south, east, north)
    if any(value is not None for value in bounds) and any(value is None for value in bounds):
        raise HTTPException(422, "Map filtering requires west, south, east, and north bounds")
    if west is not None and east is not None and west > east or south is not None and north is not None and south > north:
        raise HTTPException(422, "Map bounds are invalid")
    query = select(Item).where(Item.status.notin_(["archived", "recovered"])).order_by(Item.occurred_at.asc() if sort_by == "date_asc" else desc(Item.occurred_at))
    if user is None:
        query = query.where(Item.visibility == "public")
    elif user.role != "administrator":
        query = query.where((Item.visibility == "public") | (Item.user_id == user.id))
    if report_type:
        query = query.where(Item.report_type == report_type)
    if category:
        query = query.where(Item.category == category)
    if date_from:
        query = query.where(Item.occurred_at >= datetime.combine(date_from, dt_time.min, tzinfo=timezone.utc))
    if date_to:
        query = query.where(Item.occurred_at < datetime.combine(date_to + timedelta(days=1), dt_time.min, tzinfo=timezone.utc))
    items = db.scalars(query.limit(1000)).all()
    term = search.strip().casefold() if search else ""
    results = []
    for item in items:
        point = approximate_coordinates(item)
        if point is None:
            continue
        lat, lon = point
        # Bounding boxes are applied to the public approximation, never the exact location.
        if west is not None and east is not None and not (west <= lon <= east):
            continue
        if south is not None and north is not None and not (south <= lat <= north):
            continue
        location = public_location(item.location)
        if term and term not in f"{item.name} {item.category} {item.color} {item.description} {location}".casefold():
            continue
        results.append({"id": item.id, "report_type": item.report_type, "name": item.name, "category": item.category,
                        "color": item.color, "description": item.description, "location": location,
                        "occurred_at": item.occurred_at.isoformat(), "status": item.status,
                        "image_url": item.image_url, "images": [{"id": image.id, "url": f"/api/public/items/{item.id}/images/{image.id}" if item.visibility == "public" else f"/api/items/{item.id}/images/{image.id}"} for image in item.images],
                        "map_latitude": lat, "map_longitude": lon, "location_available": True})
    return results


@app.get("/api/items/{item_id}/nearby")
def nearby_found_items(item_id: int, radius_km: float = Query(default=25, ge=1, le=50),
                       user: User = Depends(current_user), db: Session = Depends(get_db)):
    lost = item_for_user(db, item_id, user)
    if lost.report_type != "lost":
        raise HTTPException(422, "Nearby found reports are available for lost-item reports")
    if lost.latitude is None or lost.longitude is None:
        return {"items": [], "message": "Add a map location to this lost report to discover nearby found items."}
    from .matching import score_pair
    found_items = db.scalars(select(Item).where(Item.report_type == "found", Item.visibility == "public", Item.status.notin_(["archived", "recovered"])).order_by(desc(Item.created_at)).limit(1000)).all()
    results = []
    for found in found_items:
        distance = distance_km(lost, found)
        if distance is None or distance > radius_km:
            continue
        factors = score_pair(lost, found)
        if factors["score"] < 34:
            continue
        results.append({"item": public_item(found), "score": factors["score"],
                        "distance_km": round(distance * 2) / 2,
                        "location_score": factors["components"].get("distance", {}).get("score", 0),
                        "explanation": "Potential match ranked using photo, item details, category, report date and approximate distance. AI does not verify ownership."})
    results.sort(key=lambda row: (-row["score"], row["distance_km"]))
    return {"items": results, "message": "Distances are approximate. Ownership must be verified privately."}


def _duplicate_candidates(db: Session, item: Item):
    from .matching import image_similarity, text_similarity
    query = select(Item).where(Item.report_type == item.report_type, Item.id != item.id, Item.visibility == item.visibility)
    if item.visibility == "private":
        query = query.where(Item.user_id == item.user_id)
    candidates = db.scalars(query.order_by(desc(Item.created_at)).limit(300)).all()
    text = " ".join([item.name, item.category, item.color, item.description, item.location])
    for other in candidates:
        other_text = " ".join([other.name, other.category, other.color, other.description, other.location])
        textual = text_similarity(text, other_text)
        visual, _ = image_similarity(item, other)
        score = round(max(textual * 100, (visual or 0) * 100))
        if score < 82 or (textual < .70 and (visual or 0) < .90):
            continue
        old, new = sorted((item.id, other.id))
        found = db.scalar(select(DuplicateReport.id).where(DuplicateReport.item_id == old, DuplicateReport.possible_duplicate_id == new))
        if found:
            continue
        db.add(DuplicateReport(item_id=old, possible_duplicate_id=new, score=score))
        db.add(Notification(user_id=item.user_id, title="A similar report already exists", message="LOCATO found a report with similar details. The reports remain separate while campus services review them.", item_id=item.id))
        audit(db, item.user_id, "possible_duplicate_detected", "item", item.id, f"Potentially similar report {other.id}; score {score}%")


async def _prepare_upload(file) -> tuple[bytes, str, str, dict]:
    allowed = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    if file.content_type not in allowed:
        raise HTTPException(415, "Upload a JPEG, PNG, or WebP image")
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"Each image must be smaller than {settings.max_upload_mb} MB")
    try:
        validate_image(data, file.content_type)
        feature = await asyncio.to_thread(image_features, data)
    except ValueError as exc:
        raise HTTPException(415, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(503, "The local image matching model is unavailable") from exc
    return data, allowed[file.content_type], file.content_type, feature


def _save_image(db: Session, item: Item, user: User, prepared: tuple[bytes, str, str, dict]):
    data, suffix, mime_type, features = prepared
    storage_url = store_image(data, suffix, mime_type)
    image = ItemImage(item_id=item.id, storage_url=storage_url, mime_type=mime_type, size_bytes=len(data))
    db.add(image)
    item.image_url = f"/api/items/{item.id}/image"
    item.image_features = append_item_image(item.image_features, features)
    audit(db, user.id, "image_uploaded", "item", item.id, f"Local MobileNetV3 embedding generated ({len(data)} bytes)")


@app.post("/api/items")
async def create_item(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    prepared_images = []
    try:
        if "multipart/form-data" in request.headers.get("content-type", ""):
            form = await request.form()
            raw = form.get("payload")
            if not raw:
                raise HTTPException(422, "Report details are required")
            payload = ItemIn.model_validate_json(str(raw))
            uploads = [value for key, value in form.multi_items() if key == "images" and isinstance(value, StarletteUploadFile) and value.filename]
            if len(uploads) > 5:
                raise HTTPException(422, "Upload no more than five photos per report")
            prepared_images = [await _prepare_upload(file) for file in uploads]
        else:
            payload = ItemIn.model_validate(await request.json())
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, f"Invalid report details: {str(exc)[:300]}") from exc
    if payload.report_type == "found" and (not payload.secret_question or not payload.secret_answer):
        raise HTTPException(422, "Found reports require a private ownership question and answer")
    item = Item(report_type=payload.report_type, name=payload.name.strip(), category=payload.category.strip(), description=payload.description.strip(), color=payload.color.strip(), occurred_at=payload.occurred_at,
                location=payload.location.strip(), latitude=payload.latitude, longitude=payload.longitude, hide_location_on_map=payload.hide_location_on_map,
                distinguishing=payload.distinguishing.strip(), contact_preference=payload.contact_preference, storage_location=payload.storage_location.strip(), visibility=payload.visibility, user_id=user.id)
    db.add(item); db.flush()
    for prepared in prepared_images:
        _save_image(db, item, user, prepared)
    if payload.report_type == "found":
        db.add(VerificationQuestion(item_id=item.id, question=payload.secret_question.strip(), answer_hash=answer_digest(payload.secret_answer)))
    audit(db, user.id, f"{payload.report_type}_reported", "item", item.id)
    _duplicate_candidates(db, item)
    db.commit(); db.refresh(item)
    recalculate_matches(db)
    return public_item(item, True)


@app.get("/api/items/{item_id}")
def get_item(item_id: int, user: User | None = Depends(optional_current_user), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if not item or item.status == "archived" or (item.visibility != "public" and not user):
        raise HTTPException(404, "Report not found")
    can_edit = bool(user and (user.role == "administrator" or item.user_id == user.id))
    if item.visibility != "public" and not can_edit:
        raise HTTPException(404, "Report not found")
    value = {**public_item(item, True), "can_edit": can_edit}
    if can_edit:
        value["private_location"] = {"latitude": item.latitude, "longitude": item.longitude}
    return value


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
    prepared = await _prepare_upload(file)
    _save_image(db, item, user, prepared)
    _duplicate_candidates(db, item)
    db.commit(); db.refresh(item)
    recalculate_matches(db)
    return {"image_url": item.image_url, "images": [{"id": image.id, "url": f"/api/items/{item.id}/images/{image.id}"} for image in item.images], "analysis": {"model": "MobileNetV3-Small", "provider": "local_cpu", "status": "complete"}}


@app.get("/api/items/{item_id}/image")
def view_image(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    if not item or (item.visibility != "public" and item.user_id != user.id and user.role != "administrator"):
        raise HTTPException(404, "Image not found")
    image = db.scalar(select(ItemImage).where(ItemImage.item_id == item.id).order_by(desc(ItemImage.created_at)))
    if not image: raise HTTPException(404, "Image not found")
    if image.storage_url.startswith("gs://"):
        try:
            from google.cloud import storage
            bucket_name, object_name = image.storage_url[5:].split("/", 1)
            blob = storage.Client().bucket(bucket_name).blob(object_name)
            return Response(content=blob.download_as_bytes(), media_type=image.mime_type, headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})
        except Exception as exc:
            raise HTTPException(503, "Image storage is temporarily unavailable") from exc
    local_path = UPLOADS_DIR / Path(image.storage_url).name
    if not local_path.exists(): raise HTTPException(404, "Image file is unavailable")
    return FileResponse(local_path, media_type=image.mime_type)


@app.get("/api/items/{item_id}/images/{image_id}")
def view_item_image(item_id: int, image_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    item = db.get(Item, item_id)
    image = db.scalar(select(ItemImage).where(ItemImage.id == image_id, ItemImage.item_id == item_id))
    if not item or not image or (item.visibility != "public" and item.user_id != user.id and user.role != "administrator"):
        raise HTTPException(404, "Image not found")
    if image.storage_url.startswith("gs://"):
        try:
            from google.cloud import storage
            bucket_name, object_name = image.storage_url[5:].split("/", 1)
            blob = storage.Client().bucket(bucket_name).blob(object_name)
            return Response(content=blob.download_as_bytes(), media_type=image.mime_type, headers={"Cache-Control": "private, max-age=3600"})
        except Exception as exc:
            raise HTTPException(503, "Image storage is temporarily unavailable") from exc
    local_path = UPLOADS_DIR / Path(image.storage_url).name
    if not local_path.exists(): raise HTTPException(404, "Image file is unavailable")
    return FileResponse(local_path, media_type=image.mime_type, headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/search/image")
async def search_by_image(file: UploadFile = File(...), report_type: str | None = Form(None), category: str | None = Form(None),
                          color: str | None = Form(None), location: str | None = Form(None), date_from: str | None = Form(None),
                          date_to: str | None = Form(None), sort_by: str = Form("confidence"),
                          user: User | None = Depends(optional_current_user), db: Session = Depends(get_db)):
    prepared = await _prepare_upload(file)
    query = select(Item).where(Item.status.notin_(["archived", "recovered"]))
    if user is None:
        query = query.where(Item.visibility == "public")
    elif user.role != "administrator":
        query = query.where((Item.visibility == "public") | (Item.user_id == user.id))
    if report_type in {"lost", "found"}: query = query.where(Item.report_type == report_type)
    if category: query = query.where(Item.category.ilike(f"%{category}%"))
    if color: query = query.where(Item.color.ilike(f"%{color}%"))
    if location: query = query.where(Item.location.ilike(f"%{location}%"))
    try:
        if date_from: query = query.where(Item.occurred_at >= datetime.combine(date.fromisoformat(date_from), dt_time.min, tzinfo=timezone.utc))
        if date_to: query = query.where(Item.occurred_at < datetime.combine(date.fromisoformat(date_to) + timedelta(days=1), dt_time.min, tzinfo=timezone.utc))
    except ValueError as exc:
        raise HTTPException(422, "Dates must use YYYY-MM-DD format") from exc
    candidates = db.scalars(query.limit(300)).all()
    source_features = {"model": "MobileNetV3-Small (timm/mobilenetv3_small_100.lamb_in1k)", "images": [prepared[3]]}
    results = []
    for item in candidates:
        score, parts = local_image_similarity(source_features, item.image_features)
        if score is not None:
            results.append({**public_item(item), "image_similarity_score": round(score * 100), "visual_signals": {key: round(value * 100) for key, value in parts.items()}})
    if sort_by == "date":
        results.sort(key=lambda value: value["occurred_at"], reverse=True)
    else:
        results.sort(key=lambda value: value["image_similarity_score"], reverse=True)
    return results[:100]


@app.get("/api/matches")
def list_matches(status: str | None = None, sort_by: str = "confidence", user: User = Depends(current_user), db: Session = Depends(get_db)):
    ordering = desc(Match.created_at) if sort_by == "date" else desc(Match.score)
    query = select(Match).join(Item, Match.lost_item_id == Item.id).order_by(ordering)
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


@app.post("/api/matches/{match_id}/availability")
def confirm_availability(match_id: int, payload: AvailabilityIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if match.found_item.user_id != user.id and user.role not in {"staff", "administrator"}:
        raise HTTPException(403, "Only the finder or campus staff can confirm availability")
    if match.status not in {"potential", "disputed", "verification_pending", "verified", "collection_scheduled"}:
        raise HTTPException(409, "This match is not open for availability confirmation")
    confirmation = db.scalar(select(AvailabilityConfirmation).where(AvailabilityConfirmation.match_id == match.id))
    if confirmation:
        confirmation.available = payload.available
        confirmation.confirmed_by = user.id
        confirmation.created_at = now_utc()
    else:
        db.add(AvailabilityConfirmation(match_id=match.id, confirmed_by=user.id, available=payload.available))
    state = "available" if payload.available else "no longer available"
    for owner_id, item_id in ((match.lost_item.user_id, match.lost_item_id), (match.found_item.user_id, match.found_item_id)):
        db.add(Notification(user_id=owner_id, title="Finder updated item availability", message=f"The finder marked the potential item {state}. This does not verify ownership.", item_id=item_id))
    audit(db, user.id, "availability_confirmed", "match", match.id, state)
    db.commit()
    return {"status": state, "ownership_verified": False}


@app.post("/api/fraud-reports")
def create_fraud_report(payload: FraudIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if payload.item_id and not db.get(Item, payload.item_id): raise HTTPException(404, "Report not found")
    if payload.match_id:
        match = db.get(Match, payload.match_id)
        if not match: raise HTTPException(404, "Match not found")
        if user.role not in {"staff", "administrator"} and user.id not in {match.lost_item.user_id, match.found_item.user_id}:
            raise HTTPException(403, "Only a match participant or campus staff can report this match")
    report = FraudReport(reporter_id=user.id, item_id=payload.item_id, match_id=payload.match_id, reason=payload.reason.strip(), details=payload.details.strip())
    db.add(report); db.flush()
    for admin_id in db.scalars(select(User.id).where(User.role == "administrator")):
        db.add(Notification(user_id=admin_id, title="A report needs moderation", message="A campus member submitted a private moderation report for review."))
    audit(db, user.id, "fraud_report_submitted", "fraud_report", report.id, payload.reason.strip())
    db.commit()
    return {"id": report.id, "status": report.status, "message": "The report was sent privately to campus administrators."}


@app.get("/api/admin/fraud-reports")
def admin_fraud_reports(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    reports = db.scalars(select(FraudReport).order_by(desc(FraudReport.created_at)).limit(200)).all()
    return [{"id": row.id, "item_id": row.item_id, "match_id": row.match_id, "reason": row.reason, "details": row.details,
             "status": row.status, "resolution": row.resolution, "created_at": row.created_at.isoformat()} for row in reports]


@app.patch("/api/admin/fraud-reports/{report_id}")
def review_fraud_report(report_id: int, payload: FraudReviewIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    report = db.get(FraudReport, report_id)
    if not report: raise HTTPException(404, "Moderation report not found")
    report.status = payload.status; report.reviewed_by = user.id; report.resolution = payload.resolution.strip()
    audit(db, user.id, "fraud_report_reviewed", "fraud_report", report.id, payload.status)
    db.commit()
    return {"id": report.id, "status": report.status}


@app.get("/api/admin/duplicates")
def admin_duplicates(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    reports = db.scalars(select(DuplicateReport).order_by(desc(DuplicateReport.created_at)).limit(200)).all()
    return [{"id": row.id, "item": public_item(db.get(Item, row.item_id)), "possible_duplicate": public_item(db.get(Item, row.possible_duplicate_id)),
             "score": row.score, "status": row.status, "created_at": row.created_at.isoformat()} for row in reports]


@app.post("/api/admin/duplicates/{duplicate_id}/review")
def review_duplicate(duplicate_id: int, payload: ReviewIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    row = db.get(DuplicateReport, duplicate_id)
    if not row: raise HTTPException(404, "Duplicate report not found")
    row.status = "confirmed" if payload.approve else "dismissed"; row.reviewed_by = user.id
    audit(db, user.id, "duplicate_reviewed", "duplicate_report", row.id, payload.note[:1000])
    db.commit()
    return {"id": row.id, "status": row.status}


@app.post("/api/matches/{match_id}/handover-qr")
def create_handover_qr(match_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if user.id not in {match.lost_item.user_id, match.found_item.user_id} and user.role not in {"staff", "administrator"}:
        raise HTTPException(403, "Only match participants or campus staff can create a handover code")
    if match.status != "collection_scheduled":
        raise HTTPException(409, "Ownership must be reviewed and collection scheduled before handover")
    now = now_utc()
    for previous in db.scalars(select(HandoverCode).where(HandoverCode.match_id == match.id, HandoverCode.redeemed_at.is_(None))).all():
        previous.expires_at = now
    token_value = secrets.token_urlsafe(32)
    code = HandoverCode(match_id=match.id, token_digest=handover_digest(token_value), created_by=user.id, expires_at=now + timedelta(hours=24))
    db.add(code); audit(db, user.id, "handover_qr_created", "match", match.id, "One-time code expires in 24 hours")
    db.commit()
    import qrcode
    qr = qrcode.make(token_value)
    output = BytesIO(); qr.save(output, format="PNG")
    return {"qr_data_url": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii"), "token": token_value, "expires_at": code.expires_at.isoformat()}


@app.post("/api/matches/{match_id}/handover-verify")
def verify_handover(match_id: int, payload: HandoverIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    match = db.get(Match, match_id)
    if not match: raise HTTPException(404, "Match not found")
    if user.id not in {match.lost_item.user_id, match.found_item.user_id} and user.role not in {"staff", "administrator"}:
        raise HTTPException(403, "Only match participants or campus staff can record this handover")
    if match.status != "collection_scheduled": raise HTTPException(409, "Collection must be scheduled before handover")
    digest = handover_digest(payload.token)
    code = db.scalar(select(HandoverCode).where(HandoverCode.match_id == match.id, HandoverCode.token_digest == digest))
    expiry = code.expires_at.replace(tzinfo=timezone.utc) if code and code.expires_at and code.expires_at.tzinfo is None else code.expires_at if code else None
    if not code or code.redeemed_at or expiry < now_utc(): raise HTTPException(422, "Handover code is invalid, expired, or already used")
    code.redeemed_at = now_utc(); match.status = "recovered"
    match.lost_item.status = "recovered"; match.found_item.status = "recovered"
    db.add(RecoveryRecord(item_id=match.found_item_id, match_id=match.id, status="recovered", responsible_user_id=user.id, note="One-time QR handover recorded"))
    for owner_id, item_id in ((match.lost_item.user_id, match.lost_item_id), (match.found_item.user_id, match.found_item_id)):
        db.add(Notification(user_id=owner_id, title="Item handover recorded", message="Campus services recorded the verified handover. The item is marked recovered.", item_id=item_id))
    audit(db, user.id, "qr_handover_verified", "match", match.id, "One-time QR token redeemed")
    db.commit()
    return {"status": "recovered", "message": "The one-time handover code was accepted and the return was recorded."}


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
    return [{"id": n.id, "title": n.title, "message": n.message, "read": n.read, "item_id": n.item_id, "priority": n.priority, "created_at": n.created_at.isoformat()} for n in values]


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
            "fraud_pending": db.scalar(select(func.count(FraudReport.id)).where(FraudReport.status == "pending")), "duplicates_pending": db.scalar(select(func.count(DuplicateReport.id)).where(DuplicateReport.status == "pending")),
            "recovered": db.scalar(select(func.count(Item.id)).where(Item.status == "recovered"))}


if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")

