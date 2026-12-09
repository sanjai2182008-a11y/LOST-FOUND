"""Compatibility facade for local visual feature extraction.

Image data is processed on-device/server CPU with the bundled open-source
MobileNetV3 model. This module deliberately makes no paid API requests.
"""
from .image_embeddings import image_features


def analyze_image(data: bytes, mime_type: str) -> dict:
    return {"source": "local_mobilenetv3", **image_features(data)}
