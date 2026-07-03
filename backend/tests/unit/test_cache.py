import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import json
from unittest.mock import MagicMock, patch
from cache import redis_cache_key, redis_get, redis_set, qdrant_cache_get

def test_redis_key_is_deterministic():
    key1 = redis_cache_key("t1", [{"role": "user", "content": "hi"}])
    key2 = redis_cache_key("t1", [{"role": "user", "content": "hi"}])
    assert key1 == key2
    assert key1.startswith("tapiod:cache:")

def test_redis_key_differs_by_tenant():
    key1 = redis_cache_key("t1", [{"role": "user", "content": "hi"}])
    key2 = redis_cache_key("t2", [{"role": "user", "content": "hi"}])
    assert key1 != key2

def test_redis_get_returns_none_on_miss():
    mock_client = MagicMock()
    mock_client.get.return_value = None
    result = redis_get(mock_client, "t1", [])
    assert result is None

def test_redis_get_returns_cached_value():
    mock_client = MagicMock()
    mock_client.get.return_value = json.dumps({"choices": [{"message": {"content": "Paris"}}]})
    result = redis_get(mock_client, "t1", [{"role": "user", "content": "capital?"}])
    assert result is not None
    assert "Paris" in result

def test_qdrant_cache_get_returns_none_below_threshold():
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.70
    mock_point.payload = {"response": "cached answer", "prompt": "capital of France"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "capital of France", threshold=0.85)
    assert result is None

def test_qdrant_cache_get_returns_response_above_threshold():
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.92
    mock_point.payload = {"response": "cached answer", "prompt": "capital of France"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "capital of France", threshold=0.85)
    assert result == "cached answer"

def test_qdrant_cache_get_rejects_different_entity_despite_high_cosine():
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.92
    mock_point.payload = {"response": "New Delhi is the capital of India.", "prompt": "capital of India"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "capital of France", threshold=0.85)
    assert result is None

def test_qdrant_cache_get_rejects_at_exact_overlap_threshold_boundary():
    # "capital of France" vs "capital of India" share keyword {"capital"} out of
    # 2 keywords each -> overlap == 0.5 exactly. Passing keyword_threshold=0.5
    # means the gate check is `0.5 > 0.5`, which must be False (a miss). If the
    # `>` in cache.py were ever loosened to `>=`, this would wrongly hit.
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.92
    mock_point.payload = {"response": "New Delhi is the capital of India.", "prompt": "capital of India"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "capital of France",
                               threshold=0.85, keyword_threshold=0.5)
    assert result is None

def test_qdrant_cache_get_accepts_genuine_paraphrase():
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.92
    mock_point.payload = {"response": "Paris is the capital of France.", "prompt": "capital of France"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "what's the capital of France?", threshold=0.85)
    assert result == "Paris is the capital of France."

def test_qdrant_cache_get_rejects_different_numbers_despite_subset_overlap():
    # "9 times 9" -> {"9", "times"} (duplicate "9" collapses in a set) is a
    # keyword subset of "7 times 9" -> {"7", "times", "9"}, which would score
    # overlap 1.0 under the plain set formula despite being a different
    # calculation with a different answer. Numbers must match exactly.
    mock_qdrant = MagicMock()
    mock_point = MagicMock()
    mock_point.score = 0.95
    mock_point.payload = {"response": "9 times 9 is 81.", "prompt": "What is 9 times 9?"}
    mock_qdrant.query_points.return_value.points = [mock_point]
    result = qdrant_cache_get(mock_qdrant, [0.1] * 384, "t1", "What is 7 times 9?", threshold=0.85)
    assert result is None
