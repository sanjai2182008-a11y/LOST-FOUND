import pytest
import sys
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main
from app.database import Base, get_db
from app.models import User
from app.security import hash_password


@pytest.fixture
def client():
    test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestSession = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(test_engine)

    def override_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[get_db] = override_db
    with TestSession() as db:
        db.add(User(name="Campus Admin", email="admin@test.example", password_hash=hash_password("AdminPass123!"), role="administrator"))
        db.commit()
    with TestClient(main.app) as test_client:
        yield test_client
    main.app.dependency_overrides.clear()
    test_engine.dispose()


def register(client, name, email, password="MemberPass123!", role="student"):
    result = client.post("/api/auth/register", json={"name": name, "email": email, "password": password})
    assert result.status_code == 200, result.text
    return result.json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}
