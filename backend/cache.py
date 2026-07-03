import hashlib
import json
import re
import time
from typing import Optional

from qdrant_client.models import Filter, FieldCondition, MatchValue

_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "of", "in", "on", "to",
    "what", "s", "for", "and", "or", "do", "does", "did", "how", "can",
    "could", "would", "should", "will", "i", "you", "it", "this", "that",
    "please", "me", "tell", "at", "with",
}


def _keywords(text: str) -> set:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if t not in _STOPWORDS}


def _keyword_overlap(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    # Numbers are entities, not fuzzy content words: a set collapses repeated
    # digits (e.g. "9 times 9" -> {"9"}), which can make one prompt's numbers
    # look like a subset of another's ("7 times 9" -> {"7","9"}) even though
    # they're different calculations. Require exact digit agreement first.
    a_nums = {t for t in a if t.isdigit()}
    b_nums = {t for t in b if t.isdigit()}
    if a_nums != b_nums:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def redis_cache_key(tenant_id: str, messages: list) -> str:
    payload = json.dumps(
        {"tenant_id": tenant_id, "messages": messages},
        sort_keys=True,
    )
    return f"tapiod:cache:{hashlib.sha256(payload.encode()).hexdigest()}"


def redis_get(redis_client, tenant_id: str, messages: list) -> Optional[str]:
    try:
        key = redis_cache_key(tenant_id, messages)
        return redis_client.get(key)
    except Exception:
        return None


def redis_set(redis_client, tenant_id: str, messages: list,
              response_json: str, ttl: int = 3600):
    try:
        key = redis_cache_key(tenant_id, messages)
        redis_client.setex(key, ttl, response_json)
    except Exception:
        pass


def qdrant_cache_get(qdrant, vec: list, tenant_id: str, prompt: str,
                      threshold: float = 0.85, keyword_threshold: float = 0.6) -> Optional[str]:
    try:
        response = qdrant.query_points(
            collection_name="semantic_cache_384",
            query=vec,
            query_filter=Filter(
                must=[FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))]
            ),
            limit=5,
        )
        query_keywords = _keywords(prompt)
        for point in response.points:
            if point.score <= threshold:
                continue
            candidate_keywords = _keywords(point.payload.get("prompt", ""))
            if _keyword_overlap(query_keywords, candidate_keywords) > keyword_threshold:
                return point.payload.get("response")
    except Exception:
        pass
    return None


def qdrant_cache_set(qdrant, vec: list, tenant_id: str, prompt: str, response_text: str):
    import uuid
    try:
        qdrant.upsert(
            collection_name="semantic_cache_384",
            points=[{
                "id": str(uuid.uuid4()),
                "vector": vec,
                "payload": {
                    "tenant_id": tenant_id,
                    "prompt": prompt,
                    "response": response_text,
                    "timestamp": int(time.time()),
                },
            }],
        )
    except Exception:
        pass
