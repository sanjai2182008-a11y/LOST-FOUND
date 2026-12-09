"""Explainable, deterministic scoring used by the Match Decision agent."""
import json
import math
import re
from datetime import datetime, timezone

WEIGHTS = {"image": .27, "description": .18, "category": .15, "color": .05, "location": .10, "time": .13, "distance": .12}
STOP = {"the", "and", "with", "from", "near", "was", "were", "this", "that", "have", "lost", "found", "item", "its", "for", "about", "into"}
CATEGORY_ALIASES = {"electronics": {"electronics", "device", "laptop", "phone", "tablet"}, "id": {"id", "student id", "card", "identification"}, "bags": {"bag", "backpack", "bags"}, "books": {"book", "notebook", "books", "stationery"}}


def tokens(value: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", (value or "").lower()) if len(word) > 2 and word not in STOP}


def text_similarity(a: str, b: str) -> float:
    left, right = tokens(a), tokens(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def category_similarity(a: str, b: str) -> float:
    x, y = (a or "").lower(), (b or "").lower()
    if x == y:
        return 1.0
    for group in CATEGORY_ALIASES.values():
        if x in group and y in group:
            return .9
    return .0


def _features(item):
    try:
        return json.loads(item.image_features or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _embedding(item):
    try:
        return json.loads(item.text_embedding or "null")
    except (TypeError, json.JSONDecodeError):
        return None


def _cosine(a, b):
    if not a or not b or len(a) != len(b):
        return None
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** .5
    norm_b = sum(y * y for y in b) ** .5
    return max(0.0, min(1.0, dot / (norm_a * norm_b))) if norm_a and norm_b else None


def image_similarity(lost, found) -> tuple[float | None, str]:
    a, b = _features(lost), _features(found)
    from .image_embeddings import local_image_similarity
    visual, parts = local_image_similarity(a, b)
    if visual is not None:
        return visual, (f"Local MobileNetV3 image embeddings are {round(parts['embedding'] * 100)}% similar; "
                        f"color and shape cues are {round(parts['color'] * 100)}% and {round(parts['shape'] * 100)}% similar. This is not identity proof.")
    # Retain compatibility with images analyzed by older deployments.
    a = a.get("legacy_features", a)
    b = b.get("legacy_features", b)
    if not a or not b or a.get("source") != "configured_vision" or b.get("source") != "configured_vision":
        return None, "Image comparison is unavailable because one or both reports do not have an image embedding."
    facts_a = " ".join([a.get("category", ""), a.get("color", ""), " ".join(a.get("visible_features", [])), a.get("brand", "")])
    facts_b = " ".join([b.get("category", ""), b.get("color", ""), " ".join(b.get("visible_features", [])), b.get("brand", "")])
    return text_similarity(facts_a, facts_b), "Compared model-extracted visible features; this is not identity proof."


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def distance_km(a, b) -> float | None:
    """Haversine distance between reports, using private coordinates only."""
    coordinates = (getattr(a, "latitude", None), getattr(a, "longitude", None),
                   getattr(b, "latitude", None), getattr(b, "longitude", None))
    if None in coordinates:
        return None
    lat1, lat2 = math.radians(coordinates[0]), math.radians(coordinates[2])
    dlat = lat2 - lat1
    dlon = math.radians(coordinates[3] - coordinates[1])
    arc = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(arc)))


def score_pair(lost, found) -> dict:
    image, image_note = image_similarity(lost, found)
    semantic = _cosine(_embedding(lost), _embedding(found))
    description = semantic if semantic is not None else text_similarity(" ".join([lost.name, lost.description, lost.distinguishing]), " ".join([found.name, found.description, found.distinguishing]))
    category = category_similarity(lost.category, found.category)
    color = 1.0 if (lost.color or "").strip().casefold() and (lost.color or "").strip().casefold() == (found.color or "").strip().casefold() else text_similarity(lost.color, found.color)
    # Location labels are human-entered campus names. Word overlap allows nearby named spaces to score modestly.
    location = text_similarity(lost.location, found.location)
    distance = distance_km(lost, found)
    distance_score = max(0.0, 1 - distance / 20) if distance is not None else None
    hours = abs((_aware(lost.occurred_at) - _aware(found.occurred_at)).total_seconds()) / 3600
    time = max(0.0, 1 - hours / (24 * 14))
    contributions = {"image": image, "description": description, "category": category, "color": color, "location": location, "time": time, "distance": distance_score}
    available = {key: weight for key, weight in WEIGHTS.items() if contributions[key] is not None}
    total_weight = sum(available.values()) or 1.0
    score = round(sum((contributions[key] or 0) * weight for key, weight in available.items()) / total_weight * 100)
    factors = {
        "score": score,
        "band": "high" if score >= 85 else "possible" if score >= 60 else "low",
        "components": {key: {"score": round((value or 0) * 100), "weight_percent": round(available[key] / total_weight * 100)} for key, value in contributions.items() if key in available},
        "unavailable": ["image"] if image is None else [],
        "description_method": "semantic_embedding" if semantic is not None else "keyword_overlap_fallback",
        "notes": {"image": image_note, "description": f"{round(description * 100)}% semantic similarity." if semantic is not None else f"{round(description * 100)}% shared item terms (keyword fallback).", "category": "Categories align." if category else "Categories differ.", "color": "Colors align." if color >= .8 else "Color overlap is limited.", "location": f"{round(location * 100)}% shared location terms.", "time": f"Reports are {hours:.0f} hours apart.", "distance": "Locations are nearby; distance is one modest signal." if distance is not None and distance_score >= .5 else "Location distance is considered alongside photos, category, colour, description and date." if distance is not None else "Distance is unavailable because one or both reports have no selected coordinates."},
        "recommendation_only": True,
    }
    if distance is not None:
        # The app reports approximate distance only. Never serialize raw coordinates here.
        factors["distance_km"] = round(distance * 2) / 2
    return factors
