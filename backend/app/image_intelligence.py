"""Optional backend-only vision integration. No model means no image claims."""
import base64
import json
import urllib.request
from .config import settings


def analyze_image(data: bytes, mime_type: str) -> dict | None:
    if not settings.openai_api_key:
        return None
    encoded = base64.b64encode(data).decode()
    body = {
        "model": settings.openai_model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Describe only visible item features for lost-and-found matching. Return one JSON object with category, color, brand (or empty string), and visible_features (array). Do not infer ownership or identity."},
            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
        ]}],
        "response_format": {"type": "json_object"}, "max_tokens": 220,
    }
    request = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=json.dumps(body).encode(), headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            result = json.loads(response.read())
        parsed = json.loads(result["choices"][0]["message"]["content"])
        return {"source": "configured_vision", "category": str(parsed.get("category", ""))[:60], "color": str(parsed.get("color", ""))[:60], "brand": str(parsed.get("brand", ""))[:60], "visible_features": [str(x)[:80] for x in parsed.get("visible_features", [])[:10]]}
    except Exception:
        return None
