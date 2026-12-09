"""Small structured agents coordinated as one auditable matching workflow."""
import json
from datetime import timezone
from .matching import score_pair

AGENT_NAMES = [
    "Image Intelligence", "Description Analysis", "Location Intelligence", "Time Analysis",
    "Match Decision", "Ownership Verification", "Notification", "Recovery Coordination",
]


def _iso(dt):
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).isoformat()


def run_agents(lost, found, match=None):
    factors = score_pair(lost, found)
    image_available = "image" not in factors["unavailable"]
    sample_pair = bool(lost.demo_record and found.demo_record)
    return [
        {"agent_name": "Image Intelligence", "status": "complete" if image_available else "unavailable", "progress": 100, "is_demo": sample_pair, "output": {"features_compared": image_available, "message": factors["notes"]["image"]}},
        {"agent_name": "Description Analysis", "status": "complete", "progress": 100, "is_demo": sample_pair, "output": {"similarity": factors["components"]["description"]["score"], "shared_terms": sorted(set((lost.name + " " + lost.description).lower().split()) & set((found.name + " " + found.description).lower().split()))[:10]}},
        {"agent_name": "Location Intelligence", "status": "complete", "progress": 100, "is_demo": sample_pair, "output": {"similarity": factors["components"]["location"]["score"], "lost_location": lost.location, "found_location": found.location}},
        {"agent_name": "Time Analysis", "status": "complete", "progress": 100, "is_demo": sample_pair, "output": {"lost_at": _iso(lost.occurred_at), "found_at": _iso(found.occurred_at), "compatibility": factors["components"]["time"]["score"]}},
        {"agent_name": "Match Decision", "status": "complete", "progress": 100, "is_demo": sample_pair, "output": factors},
        {"agent_name": "Ownership Verification", "status": "waiting", "progress": 0, "is_demo": sample_pair, "output": {"message": "Private answer required; administrator review required."}},
        {"agent_name": "Notification", "status": "complete", "progress": 100, "is_demo": sample_pair, "output": {"message": "In-app alert queued for the report owner when score is at least 60."}},
        {"agent_name": "Recovery Coordination", "status": "waiting", "progress": 0, "is_demo": sample_pair, "output": {"lifecycle": ["reported", "matching", "verification_pending", "verified", "collection_scheduled", "recovered"]}},
    ]


def store_agent_runs(db, runs, match_id=None):
    from .models import AgentRun
    for run in runs:
        db.add(AgentRun(match_id=match_id, agent_name=run["agent_name"], status=run["status"], progress=run["progress"], output=json.dumps(run["output"]), is_demo=run["is_demo"]))
