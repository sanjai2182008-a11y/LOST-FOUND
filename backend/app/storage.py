from pathlib import Path
from uuid import uuid4
from .config import settings


def store_image(data: bytes, suffix: str, content_type: str) -> str:
    filename = f"{uuid4().hex}{suffix}"
    if settings.google_cloud_storage_bucket:
        from google.cloud import storage
        bucket = storage.Client().bucket(settings.google_cloud_storage_bucket)
        blob = bucket.blob(f"lost-found/{filename}")
        blob.upload_from_string(data, content_type=content_type)
        return f"gs://{settings.google_cloud_storage_bucket}/lost-found/{filename}"
    directory = Path("uploads")
    directory.mkdir(exist_ok=True)
    (directory / filename).write_bytes(data)
    return f"/uploads/{filename}"
