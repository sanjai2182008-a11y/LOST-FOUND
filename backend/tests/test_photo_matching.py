import json
from datetime import datetime, timezone
from io import BytesIO

from PIL import Image, ImageDraw

from app.image_embeddings import image_features, local_image_similarity
from .conftest import auth, register


def photo(kind="wallet", shade=(24, 25, 29)):
    image = Image.new("RGB", (320, 240), (164, 135, 98) if kind == "wallet" else (210, 225, 235))
    draw = ImageDraw.Draw(image)
    if kind == "wallet":
        draw.rounded_rectangle((72, 78, 248, 174), radius=16, fill=shade, outline=(60, 60, 63), width=5)
        draw.rectangle((95, 101, 225, 109), fill=(48, 48, 52))
    else:
        draw.ellipse((94, 45, 226, 178), fill=(35, 108, 180), outline=(20, 55, 90), width=7)
        draw.rectangle((147, 155, 173, 210), fill=(30, 90, 155))
    output = BytesIO()
    image.save(output, format="JPEG", quality=88)
    return output.getvalue()


def report(report_type, *, description="Black leather wallet with a small brass snap near the campus library", **extra):
    payload = {
        "report_type": report_type,
        "name": "Black wallet",
        "category": "Wallet",
        "description": description,
        "color": "Black",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "location": "North Library",
        "distinguishing": "Tiny crescent mark inside the fold",
        **extra,
    }
    if report_type == "found":
        payload.update(secret_question="What mark is inside the fold?", secret_answer="crescent")
    return payload


def multipart_report(client, bearer, data, photos):
    return client.post(
        "/api/items",
        headers=auth(bearer),
        data={"payload": json.dumps(data)},
        files=[("images", (f"photo-{index}.jpg", image, "image/jpeg")) for index, image in enumerate(photos)],
    )


def test_local_embedding_is_visual_and_ranked():
    wallet = image_features(photo("wallet"))
    wallet_alt = image_features(photo("wallet", (30, 32, 36)))
    mug = image_features(photo("mug"))
    same, parts = local_image_similarity({"images": [wallet]}, {"images": [wallet_alt]})
    unrelated, _ = local_image_similarity({"images": [wallet]}, {"images": [mug]})
    assert same is not None and unrelated is not None
    assert same > unrelated
    assert {"embedding", "color", "shape"} == set(parts)


def test_two_way_photo_match_notifications_claim_availability_and_qr_handover(client):
    owner = register(client, "Wallet Owner", "wallet-owner@test.example")
    finder = register(client, "Finder Member", "wallet-finder@test.example")
    stranger = register(client, "Other Member", "wallet-other@test.example")
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    same_photo = photo("wallet")

    lost = multipart_report(client, owner["access_token"], report("lost"), [same_photo, photo("wallet", (30, 32, 36))])
    assert lost.status_code == 200, lost.text
    assert len(lost.json()["images"]) == 2
    found = multipart_report(client, finder["access_token"], report("found"), [same_photo])
    assert found.status_code == 200, found.text
    assert len(found.json()["images"]) == 1
    second_found_payload = report("found", name="Dark leather card case", description="Black leather card case with a brass fastener found near the North Library")
    second_found = multipart_report(client, finder["access_token"], second_found_payload, [photo("wallet", (38, 39, 42))])
    assert second_found.status_code == 200, second_found.text

    owner_matches = client.get("/api/matches", headers=auth(owner["access_token"])).json()
    assert len([row for row in owner_matches if row["lost_item"]["id"] == lost.json()["id"]]) >= 2
    match = next(row for row in owner_matches if row["lost_item"]["id"] == lost.json()["id"] and row["found_item"]["id"] == found.json()["id"])
    assert match["score"] >= 60
    assert match["factors"]["components"]["image"]["score"] > 0
    assert match["factors"]["recommendation_only"] is True
    assert match["factors"]["band"] in {"possible", "high"}
    assert client.get("/api/notifications", headers=auth(owner["access_token"])).json()
    assert any("possible item match" in note["title"].lower() for note in client.get("/api/notifications", headers=auth(finder["access_token"])).json())

    question = match["verification_question"]
    denied = client.post(f"/api/matches/{match['id']}/claim", headers=auth(stranger["access_token"]), json={"question_id": question["id"], "answer": "crescent"})
    assert denied.status_code == 403
    available = client.post(f"/api/matches/{match['id']}/availability", headers=auth(finder["access_token"]), json={"available": True})
    assert available.status_code == 200 and available.json()["ownership_verified"] is False
    claim = client.post(f"/api/matches/{match['id']}/claim", headers=auth(owner["access_token"]), json={"question_id": question["id"], "answer": "crescent"})
    assert claim.status_code == 200 and "answer" not in claim.text.lower()
    approved = client.post(f"/api/matches/{match['id']}/review", headers=auth(admin["access_token"]), json={"approve": True, "note": "Private answer reviewed"})
    assert approved.status_code == 200 and approved.json()["status"] == "verified"
    scheduled = client.post(f"/api/matches/{match['id']}/recovery", headers=auth(admin["access_token"]), json={"status": "collection_scheduled", "note": "Campus desk"})
    assert scheduled.status_code == 200
    qr = client.post(f"/api/matches/{match['id']}/handover-qr", headers=auth(finder["access_token"]))
    assert qr.status_code == 200 and qr.json()["qr_data_url"].startswith("data:image/png;base64,")
    redeemed = client.post(f"/api/matches/{match['id']}/handover-verify", headers=auth(owner["access_token"]), json={"token": qr.json()["token"]})
    assert redeemed.status_code == 200 and redeemed.json()["status"] == "recovered"


def test_upload_validation_missing_images_and_duplicate_detection(client):
    owner = register(client, "Duplicate Reporter", "duplicate@test.example")
    first = client.post("/api/items", headers=auth(owner["access_token"]), json=report("lost"))
    assert first.status_code == 200 and first.json()["images"] == []
    blank = client.post("/api/items", headers=auth(owner["access_token"]), json=report("lost", name="   "))
    future = report("lost", occurred_at=datetime(2099, 1, 1, tzinfo=timezone.utc).isoformat())
    assert blank.status_code == 422
    assert client.post("/api/items", headers=auth(owner["access_token"]), json=future).status_code == 422
    bad = multipart_report(client, owner["access_token"], report("lost"), [b"not an image"])
    assert bad.status_code == 415
    too_many = multipart_report(client, owner["access_token"], report("lost"), [photo()] * 6)
    assert too_many.status_code == 422
    second = client.post("/api/items", headers=auth(owner["access_token"]), json=report("lost"))
    assert second.status_code == 200
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    duplicate_list = client.get("/api/admin/duplicates", headers=auth(admin["access_token"]))
    assert duplicate_list.status_code == 200
    assert any({row["item"]["id"], row["possible_duplicate"]["id"]} == {first.json()["id"], second.json()["id"]} for row in duplicate_list.json())


def test_image_search_and_admin_fraud_moderation(client):
    owner = register(client, "Photo Searcher", "searcher@test.example")
    item = multipart_report(client, owner["access_token"], report("lost"), [photo()])
    assert item.status_code == 200, item.text
    unrelated = multipart_report(client, owner["access_token"], report("found", name="Blue ceramic mug", category="Drinkware", color="Blue", description="Blue glazed ceramic mug recovered from the auditorium", location="Auditorium", secret_question="What is painted on the bottom?", secret_answer="number"), [photo("mug")])
    assert unrelated.status_code == 200, unrelated.text
    search = client.post("/api/search/image", headers=auth(owner["access_token"]), files={"file": ("query.jpg", photo(), "image/jpeg")})
    assert search.status_code == 200 and len(search.json()) >= 2
    assert search.json()[0]["id"] == item.json()["id"] and search.json()[0]["image_similarity_score"] > search.json()[1]["image_similarity_score"]
    issue = client.post("/api/fraud-reports", headers=auth(owner["access_token"]), json={"item_id": item.json()["id"], "reason": "Suspicious listing", "details": "I do not recognize this report."})
    assert issue.status_code == 200
    admin = client.post("/api/auth/login", json={"email": "admin@test.example", "password": "AdminPass123!"}).json()
    forbidden = client.get("/api/admin/fraud-reports", headers=auth(owner["access_token"]))
    assert forbidden.status_code == 403
    queue = client.get("/api/admin/fraud-reports", headers=auth(admin["access_token"]))
    assert queue.status_code == 200 and queue.json()[0]["id"] == issue.json()["id"]
    reviewed = client.patch(f"/api/admin/fraud-reports/{issue.json()['id']}", headers=auth(admin["access_token"]), json={"status": "resolved", "resolution": "Reviewed privately"})
    assert reviewed.status_code == 200 and reviewed.json()["status"] == "resolved"
