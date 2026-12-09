from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import main
from app.matching import distance_km
from app.schemas import ItemIn
from backend.tests.conftest import auth, register


def report_payload(**overrides):
    payload = {
        "report_type": "lost",
        "name": "Black wallet",
        "category": "Wallet",
        "description": "Black leather wallet with a silver snap and card slots.",
        "color": "Black",
        "occurred_at": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
        "location": "North Library entrance",
        "latitude": 19.0760,
        "longitude": 72.8777,
    }
    payload.update(overrides)
    return payload


def test_coordinates_require_a_pair_and_reject_non_finite_values():
    base = report_payload()
    base["longitude"] = None
    try:
        ItemIn.model_validate(base)
        assert False, "A latitude without longitude must be rejected"
    except ValueError as error:
        assert "provided together" in str(error)

    base = report_payload(latitude=float("nan"))
    try:
        ItemIn.model_validate(base)
        assert False, "Non-finite coordinates must be rejected"
    except ValueError:
        pass


def test_distance_uses_haversine_kilometres():
    west = SimpleNamespace(latitude=0.0, longitude=0.0)
    east = SimpleNamespace(latitude=0.0, longitude=1.0)
    assert round(distance_km(west, east), 1) == 111.2
    assert distance_km(west, SimpleNamespace(latitude=None, longitude=None)) is None


def test_map_returns_approximate_coordinates_and_sanitized_location(client):
    owner = register(client, "Map Owner", "map-owner@example.com")
    response = client.post("/api/items", headers=auth(owner["access_token"]), json=report_payload(location="123 Main Street, Apartment 4"))
    assert response.status_code == 200, response.text
    item = response.json()
    assert item["location"] == "Approximate area"
    assert item["location_available"] is True
    assert "latitude" not in item and "longitude" not in item

    mapped = client.get("/api/map/items", headers=auth(owner["access_token"])).json()
    assert len(mapped) == 1
    assert mapped[0]["location"] == "Approximate area"
    assert mapped[0]["map_latitude"] != 19.076
    assert mapped[0]["map_longitude"] != 72.8777
    assert "latitude" not in mapped[0] and "longitude" not in mapped[0]
    params = {"west": mapped[0]["map_longitude"] - .0001, "east": mapped[0]["map_longitude"] + .0001,
              "south": mapped[0]["map_latitude"] - .0001, "north": mapped[0]["map_latitude"] + .0001}
    assert len(client.get("/api/map/items", params=params, headers=auth(owner["access_token"])).json()) == 1
    assert client.get("/api/map/items", params={"west": 0}, headers=auth(owner["access_token"])).status_code == 422


def test_hidden_location_is_never_returned_as_a_map_pin(client):
    owner = register(client, "Private Owner", "private-owner@example.com")
    response = client.post("/api/items", headers=auth(owner["access_token"]), json=report_payload(hide_location_on_map=True))
    assert response.status_code == 200, response.text
    assert response.json()["hide_location_on_map"] is True
    assert client.get("/api/map/items", headers=auth(owner["access_token"])).json() == []


def test_existing_report_can_be_pinned_by_its_owner_only(client):
    owner = register(client, "Pin Owner", "pin-owner@example.com")
    visitor = register(client, "Pin Visitor", "pin-visitor@example.com")
    headers = auth(owner["access_token"])
    created = client.post("/api/items", headers=headers, json=report_payload(latitude=None, longitude=None))
    assert created.status_code == 200, created.text
    item_id = created.json()["id"]
    updated = client.patch(f"/api/items/{item_id}", headers=headers, json={"latitude": 19.076, "longitude": 72.8777})
    assert updated.status_code == 200, updated.text
    assert updated.json()["location_available"] is True
    assert "private_location" not in updated.json()
    owner_item = client.get(f"/api/items/{item_id}", headers=headers).json()
    assert owner_item["private_location"] == {"latitude": 19.076, "longitude": 72.8777}
    visitor_item = client.get(f"/api/items/{item_id}", headers=auth(visitor["access_token"])).json()
    assert "private_location" not in visitor_item
    assert len(client.get("/api/map/items", headers=headers).json()) == 1
    denied = client.patch(f"/api/items/{item_id}", headers=auth(visitor["access_token"]), json={"latitude": 1, "longitude": 2})
    assert denied.status_code == 403


def test_map_filters_by_report_type_category_search_and_dates(client):
    owner = register(client, "Filter Owner", "filter-owner@example.com")
    headers = auth(owner["access_token"])
    client.post("/api/items", headers=headers, json=report_payload())
    found = report_payload(report_type="found", name="Wallet found", location="South Gate", latitude=19.08, longitude=72.88,
                           secret_question="What mark?", secret_answer="tiny scratch")
    client.post("/api/items", headers=headers, json=found)

    assert len(client.get("/api/map/items?report_type=found&category=Wallet", headers=headers).json()) == 1
    assert len(client.get("/api/map/items?report_type=lost&search=wallet", headers=headers).json()) == 1
    assert client.get("/api/map/items?date_from=2099-01-01", headers=headers).json() == []
    assert client.get("/api/map/items?date_from=2026-12-10&date_to=2026-12-01", headers=headers).status_code == 422


def test_nearby_found_reports_are_ranked_and_private_to_lost_owner(client):
    lost_owner = register(client, "Lost Owner", "lost-owner@example.com")
    other_user = register(client, "Other Member", "other-member@example.com")
    lost = client.post("/api/items", headers=auth(lost_owner["access_token"]), json=report_payload())
    assert lost.status_code == 200, lost.text
    found = report_payload(report_type="found", name="Found black wallet", location="South Gate", latitude=19.08,
                           longitude=72.88, secret_question="What mark?", secret_answer="tiny scratch")
    found["occurred_at"] = datetime.now(timezone.utc).isoformat()
    result = client.post("/api/items", headers=auth(other_user["access_token"]), json=found)
    assert result.status_code == 200, result.text

    nearby = client.get(f"/api/items/{lost.json()['id']}/nearby", headers=auth(lost_owner["access_token"]))
    assert nearby.status_code == 200, nearby.text
    assert nearby.json()["items"]
    candidate = nearby.json()["items"][0]
    assert candidate["item"]["name"] == "Found black wallet"
    assert candidate["distance_km"] == 0.5
    assert candidate["score"] >= 34
    assert "latitude" not in candidate["item"] and "longitude" not in candidate["item"]
    notes = client.get("/api/notifications", headers=auth(lost_owner["access_token"])).json()
    assert any(note["title"] == "A possible item match was found" and "approximately" in note["message"] for note in notes)
    denied = client.get(f"/api/items/{lost.json()['id']}/nearby", headers=auth(other_user["access_token"]))
    assert denied.status_code == 403


def test_geocode_is_explicit_cached_and_sanitizes_exact_addresses(client, monkeypatch):
    owner = register(client, "Geo Owner", "geo-owner@example.com")
    key = "locato test street address"
    main._geocode_cache.pop(key, None)
    called = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"lat": "19.07", "lon": "72.87", "display_name": "123 Main Street, Apartment 4"}]

    def fake_get(url, **kwargs):
        called.append((url, kwargs))
        return Response()

    monkeypatch.setattr(main.httpx, "get", fake_get)
    headers = auth(owner["access_token"])
    first = client.get("/api/geocode", params={"q": "Locato test street address"}, headers=headers)
    second = client.get("/api/geocode", params={"q": "Locato test street address"}, headers=headers)
    assert first.status_code == second.status_code == 200
    assert len(called) == 1
    assert first.json()["results"][0]["display_name"] == "Approximate area"
    assert "User-Agent" in called[0][1]["headers"]
