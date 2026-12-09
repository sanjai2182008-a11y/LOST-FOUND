from datetime import datetime, timezone, timedelta

from app.models import User
from app.security import hash_password
from .conftest import auth, register


def report(name, report_type, *, category="ID card", description="Blue student ID card with a silver lanyard near North Library", occurred=None, **extra):
    data = {"report_type": report_type, "name": name, "category": category, "description": description, "color": "Blue", "occurred_at": (occurred or datetime.now(timezone.utc)).isoformat(), "location": "North Library", "distinguishing": "Small star sticker", "contact_preference": "in_app", **extra}
    return data


def test_auth_and_owner_permissions(client):
    assert client.get("/api/dashboard").status_code == 401
    student = register(client, "Student One", "one@test.example")
    lost = client.post("/api/items", headers=auth(student["access_token"]), json=report("Blue ID card", "lost"))
    assert lost.status_code == 200
    other = register(client, "Staff Member", "staff@test.example", role="staff")
    visible = client.get(f"/api/items/{lost.json()['id']}", headers=auth(other["access_token"]))
    assert visible.status_code == 200 and visible.json()["can_edit"] is False
    denied = client.patch(f"/api/items/{lost.json()['id']}", headers=auth(other["access_token"]), json={"status":"archived"})
    assert denied.status_code == 403


def test_reports_verification_notifications_and_recovery_lifecycle(client):
    student = register(client, "Student One", "owner@test.example")
    finder = register(client, "Campus Staff", "finder@test.example", role="staff")
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    promoted = client.patch(f"/api/admin/users/{finder['user']['id']}/role", headers=auth(admin["access_token"]), json={"role": "staff"})
    assert promoted.status_code == 200
    lost = client.post("/api/items", headers=auth(student["access_token"]), json=report("Blue student ID", "lost", occurred=datetime.now(timezone.utc)-timedelta(hours=2)))
    assert lost.status_code == 200, lost.text
    found_data = report("Campus ID card", "found", description="Blue student identification card on a silver lanyard near North Library entrance", occurred=datetime.now(timezone.utc), secret_question="What sticker is on the card?", secret_answer="star sticker", storage_location="Service desk")
    found = client.post("/api/items", headers=auth(finder["access_token"]), json=found_data)
    assert found.status_code == 200, found.text
    assert "distinguishing" not in found.json()
    assert "storage_location" not in found.json()
    candidates = client.get("/api/matches", headers=auth(student["access_token"])).json()
    match = next(m for m in candidates if m["lost_item"]["id"] == lost.json()["id"] and m["found_item"]["id"] == found.json()["id"])
    assert match["verification_question"]["question"] == "What sticker is on the card?"
    assert "secret_answer" not in str(match)
    claim = client.post(f"/api/matches/{match['id']}/claim", headers=auth(student["access_token"]), json={"question_id": match["verification_question"]["id"], "answer": "star sticker"})
    assert claim.status_code == 200 and "result" not in claim.json()
    review = client.post(f"/api/matches/{match['id']}/review", headers=auth(admin["access_token"]), json={"approve": True, "note": "Answer matched"})
    assert review.status_code == 200 and review.json()["status"] == "verified"
    scheduled = client.post(f"/api/matches/{match['id']}/recovery", headers=auth(admin["access_token"]), json={"status": "collection_scheduled", "note": "Collection booked"})
    assert scheduled.status_code == 200
    recovery = client.post(f"/api/matches/{match['id']}/recovery", headers=auth(admin["access_token"]), json={"status": "recovered", "note": "Returned at service desk"})
    assert recovery.status_code == 200 and recovery.json()["status"] == "recovered"
    dashboard = client.get("/api/dashboard", headers=auth(student["access_token"])).json()
    assert dashboard["recovered"] >= 1
    notes = client.get("/api/notifications", headers=auth(student["access_token"])).json()
    assert any("match" in n["title"].lower() for n in notes)


def test_image_signature_validation_and_health(client):
    user = register(client, "Student One", "image@test.example")
    item = client.post("/api/items", headers=auth(user["access_token"]), json=report("Blue ID", "lost")).json()
    response = client.post(f"/api/items/{item['id']}/image", headers=auth(user["access_token"]), files={"file": ("fake.jpg", b"not an image", "image/jpeg")})
    assert response.status_code == 415
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["image_analysis"] in {"configured", "unavailable_without_model"}


def test_admin_role_change_is_logged_and_self_demote_is_blocked(client):
    member = register(client, "Student One", "role@test.example")
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    changed = client.patch(f"/api/admin/users/{member['user']['id']}/role", headers=auth(admin["access_token"]), json={"role": "staff"})
    assert changed.status_code == 200 and changed.json()["role"] == "staff"
    blocked = client.patch(f"/api/admin/users/{admin['user']['id']}/role", headers=auth(admin["access_token"]), json={"role": "staff"})
    assert blocked.status_code == 409
    assert client.get("/api/admin/audit", headers=auth(admin["access_token"])).status_code == 200


def test_registration_cannot_grant_staff_privileges(client):
    result = client.post("/api/auth/register", json={"name":"Self Elevated","email":"elevated@test.example","password":"MemberPass123!","role":"staff"})
    assert result.status_code == 422


def test_incorrect_claim_stays_private_and_can_be_resubmitted_after_follow_up(client):
    student = register(client, "Student One", "claimant@test.example")
    finder = register(client, "Campus Staff", "finder2@test.example")
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    client.patch(f"/api/admin/users/{finder['user']['id']}/role", headers=auth(admin["access_token"]), json={"role": "staff"})
    lost = client.post("/api/items", headers=auth(student["access_token"]), json=report("Blue student ID", "lost", occurred=datetime.now(timezone.utc)-timedelta(hours=1))).json()
    found = client.post("/api/items", headers=auth(finder["access_token"]), json=report("Campus ID card", "found", description="Blue campus identification card on a silver lanyard near North Library", secret_question="What color is the lanyard?", secret_answer="silver")).json()
    match = next(m for m in client.get("/api/matches", headers=auth(student["access_token"])).json() if m["lost_item"]["id"]==lost["id"] and m["found_item"]["id"]==found["id"])
    first = client.post(f"/api/matches/{match['id']}/claim", headers=auth(student["access_token"]), json={"question_id":match["verification_question"]["id"],"answer":"red"})
    assert first.status_code == 200 and "correct" not in first.text.lower()
    rejected = client.post(f"/api/matches/{match['id']}/review", headers=auth(admin["access_token"]), json={"approve":True})
    assert rejected.status_code == 422
    review = client.post(f"/api/matches/{match['id']}/review", headers=auth(admin["access_token"]), json={"approve":False,"note":"Request another identifying detail"})
    assert review.status_code == 200 and review.json()["status"] == "disputed"
    follow_up = client.post(f"/api/admin/matches/{match['id']}/request-follow-up", headers=auth(admin["access_token"]))
    assert follow_up.status_code == 200
    second = client.post(f"/api/matches/{match['id']}/claim", headers=auth(student["access_token"]), json={"question_id":match["verification_question"]["id"],"answer":"silver"})
    assert second.status_code == 200
