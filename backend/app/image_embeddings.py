"""Local, CPU-only MobileNetV3-Small image embeddings for Findly reports."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

MODEL_NAME = "MobileNetV3-Small (timm/mobilenetv3_small_100.lamb_in1k)"
MODEL_PATH = Path(__file__).resolve().parents[1] / "model_data" / "mobilenetv3_small_100_lamb_in1k_features.onnx"
MAX_IMAGE_PIXELS = 25_000_000


@lru_cache(maxsize=1)
def _session():
    return ort.InferenceSession(str(MODEL_PATH), providers=["CPUExecutionProvider"])


def model_available() -> bool:
    return MODEL_PATH.is_file()


def validate_image(data: bytes, mime_type: str) -> tuple[int, int]:
    signatures = {
        "image/jpeg": data.startswith(b"\xff\xd8\xff"),
        "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
    }
    if mime_type not in signatures:
        raise ValueError("Upload a JPEG, PNG, or WebP image")
    if not data or not signatures[mime_type]:
        raise ValueError("Image content does not match its declared type")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Upload a JPEG, PNG, or WebP image")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("Image dimensions are too large")
            image.verify()
        with Image.open(BytesIO(data)) as image:
            return image.width, image.height
    except (OSError, SyntaxError) as exc:
        raise ValueError("Image file is corrupt or unreadable") from exc


def image_features(data: bytes) -> dict:
    """Return an L2-normalized 1024D visual embedding plus color/shape cues."""
    with Image.open(BytesIO(data)) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        ratio = image.width / max(1, image.height)
        image = ImageOps.fit(image, (224, 224), method=Image.Resampling.BILINEAR, centering=(0.5, 0.5))
        pixels = np.asarray(image, dtype=np.float32) / 255.0
    # ImageNet normalization used by the exported timm ImageNet-1k weights.
    mean = np.asarray([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.asarray([0.229, 0.224, 0.225], dtype=np.float32)
    tensor = ((pixels - mean) / std).transpose(2, 0, 1)[None, ...].astype(np.float32)
    session = _session()
    raw = session.run(["/flatten/Flatten_output_0"], {session.get_inputs()[0].name: tensor})[0][0]
    norm = float(np.linalg.norm(raw))
    embedding = raw / norm if norm else raw
    histograms = []
    for channel in range(3):
        hist, _ = np.histogram(pixels[:, :, channel], bins=8, range=(0.0, 1.0))
        hist = hist.astype(np.float32)
        hist /= max(1.0, float(hist.sum()))
        histograms.extend(hist.tolist())
    return {"embedding": embedding.astype(np.float32).round(6).tolist(), "color_histogram": [round(x, 6) for x in histograms], "aspect_ratio": round(float(ratio), 5)}


def append_item_image(current: str | None, feature: dict) -> str:
    """Append new feature data while keeping legacy feature payloads readable."""
    try:
        value = json.loads(current or "{}")
    except (TypeError, json.JSONDecodeError):
        value = {}
    if value.get("model") == MODEL_NAME and isinstance(value.get("images"), list):
        value["images"].append(feature)
    else:
        legacy = value if value else None
        value = {"model": MODEL_NAME, "images": [feature]}
        if legacy:
            value["legacy_features"] = legacy
    return json.dumps(value, separators=(",", ":"))


def _vectors(value: str | dict | None) -> list[dict]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value or {}
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed.get("images", []) if isinstance(parsed, dict) else []


def local_image_similarity(left: str | dict | None, right: str | dict | None) -> tuple[float | None, dict]:
    a, b = _vectors(left), _vectors(right)
    if not a or not b:
        return None, {}
    best = None
    for image_a in a:
        for image_b in b:
            e1, e2 = image_a.get("embedding", []), image_b.get("embedding", [])
            if len(e1) != len(e2) or not e1:
                continue
            cosine = max(0.0, min(1.0, float(np.dot(e1, e2))))
            h1, h2 = image_a.get("color_histogram", []), image_b.get("color_histogram", [])
            color = sum(min(x, y) for x, y in zip(h1, h2)) if len(h1) == len(h2) and h1 else 0.0
            r1, r2 = image_a.get("aspect_ratio", 1.0), image_b.get("aspect_ratio", 1.0)
            shape = math.exp(-abs(math.log(max(r1, 1e-6) / max(r2, 1e-6))))
            score = .75 * cosine + .15 * color + .10 * shape
            candidate = (score, {"embedding": cosine, "color": color, "shape": shape})
            if best is None or candidate[0] > best[0]:
                best = candidate
    return best if best else (None, {})
