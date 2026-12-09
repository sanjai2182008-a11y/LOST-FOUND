"""Legacy semantic hook: no external embedding service is used by Findly.

The matcher reads previously stored vectors for backwards compatibility, then
falls back to deterministic local keyword overlap for new text reports.
"""


def embed_item_text(name: str, category: str, description: str, color: str) -> None:
    return None
