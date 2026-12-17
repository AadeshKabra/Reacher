"""Per-user daily query cap for a deployment on a small free LLM plan (DAILY_QUERY_LIMIT in app.py)."""
from datetime import datetime, timezone

from pymongo import ReturnDocument


def utc_day(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")


async def take_query_slot(collection, user_id: str, limit: int, now: datetime | None = None) -> bool:
    """Count this query against the user's daily limit (UTC day). False once the limit is used up.

    The free LLM plan has a small daily token budget shared by every user, so one user can't spend it all.
    The count goes up even for a refused query; that's fine, refused queries cost nothing.
    """
    if limit <= 0 or collection is None:
        return True
    doc = await collection.find_one_and_update(
        {"user_id": user_id, "day": utc_day(now)},
        {"$inc": {"count": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return doc["count"] <= limit


DAILY_LIMIT_MESSAGE = (
    "You've used today's {limit} searches. Reacher is in beta on a small free AI plan; "
    "your searches reset at midnight UTC."
)
