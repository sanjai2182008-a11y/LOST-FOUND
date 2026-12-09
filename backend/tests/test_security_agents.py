from datetime import datetime, timezone
from types import SimpleNamespace

from app.agents import AGENT_NAMES, run_agents
from app.security import create_token, hash_password, verify_password
from app.matching import score_pair


def test_password_hashing_and_verification():
    encoded = hash_password("correct horse battery staple")
    assert encoded != "correct horse battery staple"
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("incorrect", encoded)


def test_agent_orchestration_returns_eight_structured_results():
    values = dict(name="Blue card", category="ID card", description="Blue ID card with a silver lanyard", color="Blue", occurred_at=datetime.now(timezone.utc), location="North Library", distinguishing="small star", image_features=None, text_embedding=None, demo_record=False)
    result = run_agents(SimpleNamespace(**values), SimpleNamespace(**values))
    assert [x["agent_name"] for x in result] == AGENT_NAMES
    assert all({"status", "progress", "output", "is_demo"} <= x.keys() for x in result)
    assert result[0]["status"] == "unavailable"
    assert result[0]["output"]["features_compared"] is False


def test_match_recommendation_never_claims_ownership_proof():
    values = dict(name="Blue card", category="ID card", description="Blue ID card with a silver lanyard", color="Blue", occurred_at=datetime.now(timezone.utc), location="North Library", distinguishing="small star", image_features=None, text_embedding=None)
    factors = score_pair(SimpleNamespace(**values), SimpleNamespace(**values))
    assert factors["recommendation_only"] is True
