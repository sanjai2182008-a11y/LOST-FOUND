"""Optional secure embedding service for semantic item text comparison."""
import json
import urllib.request
from .config import settings


def embed_item_text(name: str, category: str, description: str, color: str) -> list[float] | None:
    if not settings.openai_api_key:
        return None
    text = f"Item: {name}. Category: {category}. Color: {color}. Description: {description}"
    payload = {"model": settings.openai_embedding_model, "input": text}
    request = urllib.request.Request("https://api.openai.com/v1/embeddings", data=json.dumps(payload).encode(), headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.loads(response.read())
        vector = result["data"][0]["embedding"]
        return vector if len(vector) <= 4096 else None
    except Exception:
        return None
