from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from app.matching import score_pair, text_similarity


def item(**overrides):
    values = dict(name="Blue campus student ID", category="ID card", description="Blue student card on a silver lanyard found near the library", color="Blue", occurred_at=datetime.now(timezone.utc), location="North Library", distinguishing="star sticker", image_features=None, text_embedding=None)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_matching_is_explainable_and_renormalizes_missing_image():
    result = score_pair(item(), item(name="Campus ID card", occurred_at=datetime.now(timezone.utc)-timedelta(hours=2)))
    assert 0 <= result["score"] <= 100
    assert result["recommendation_only"] is True
    assert result["unavailable"] == ["image"]
    assert {"description", "category", "color", "location", "time"} <= set(result["components"])
    assert abs(sum(part["weight_percent"] for part in result["components"].values()) - 100) <= 1


def test_text_overlap_handles_empty_and_related_reports():
    assert text_similarity("", "blue backpack") == 0
    assert text_similarity("blue student card", "blue student identification card") > 0


def test_configured_image_features_are_compared():
    a = item(image_features='{"source":"configured_vision","category":"backpack","color":"navy","visible_features":["water bottle pocket"],"brand":""}')
    b = item(image_features='{"source":"configured_vision","category":"backpack","color":"navy","visible_features":["water bottle pocket"],"brand":""}')
    result = score_pair(a, b)
    assert "image" not in result["unavailable"]
    assert result["components"]["image"]["score"] == 100
