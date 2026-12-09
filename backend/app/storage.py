from pathlib import Path
from uuid import uuid4
from .config import settings
from .database import DATABASE_URL


def store_image(data: bytes, suffix: str, content_type: str) -> str:
    filename = f"{uuid4().hex}{suffix}"
    if settings.google_cloud_storage_bucket:
        from google.cloud import storage
        bucket = storage.Client().bucket(settings.google_cloud_storage_bucket)
        blob = bucket.blob(f"lost-found/{filename}")
        blob.upload_from_string(data, content_type=content_type)
        return f"gs://{settings.google_cloud_storage_bucket}/lost-found/{filename}"
    # Keep uploads beside the backend runtime regardless of its launch directory.
    directory = Path(__file__).resolve().parents[1] / "uploads"
    directory.mkdir(exist_ok=True)
    (directory / filename).write_bytes(data)
    return f"/uploads/{filename}"
