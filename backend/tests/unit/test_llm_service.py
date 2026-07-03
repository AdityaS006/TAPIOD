import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))
import asyncio
import pytest
from unittest.mock import MagicMock
import tapiod_agent.llm_service as llm_service


@pytest.mark.asyncio
async def test_raw_mode_skips_cache_routing_headroom_and_tools(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)

    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", MagicMock())
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))

    mock_qdrant_cache_get = MagicMock()
    mock_redis_get = MagicMock()
    mock_routellm_classify = MagicMock()
    mock_headroom_compress = MagicMock()
    monkeypatch.setattr(llm_service, "qdrant_cache_get", mock_qdrant_cache_get)
    monkeypatch.setattr(llm_service, "redis_get", mock_redis_get)
    monkeypatch.setattr(llm_service, "routellm_classify", mock_routellm_classify)
    monkeypatch.setattr(llm_service, "headroom_compress", mock_headroom_compress)

    hooks = llm_service.GatewayHooks()
    data = {
        "model": "fast-groq",
        "messages": [{"role": "user", "content": "name a random fruit in one word."}],
        "metadata": {"raw_mode": True},
    }
    result = await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"},
        cache=None,
        data=data,
        call_type="completion",
    )

    assert result["model"] == "fast-groq"
    assert "tools" not in result
    mock_qdrant_cache_get.assert_not_called()
    mock_redis_get.assert_not_called()
    mock_routellm_classify.assert_not_called()
    mock_headroom_compress.assert_not_called()


@pytest.mark.asyncio
async def test_normal_mode_still_calls_routing(monkeypatch):
    """Sanity check: without raw_mode, routing still runs (guards against a raw_mode check that's always true)."""
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)

    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", None)
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))
    monkeypatch.setattr(llm_service, "qdrant_cache_get", MagicMock(return_value=None))

    mock_routellm_classify = MagicMock(return_value=(0.1, "routellm_mf"))
    monkeypatch.setattr(llm_service, "routellm_classify", mock_routellm_classify)
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", MagicMock(return_value="fast-groq"))
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    hooks = llm_service.GatewayHooks()
    data = {
        "model": "fast-groq",
        "messages": [{"role": "user", "content": "hi"}],
        "metadata": {},
    }
    await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"},
        cache=None,
        data=data,
        call_type="completion",
    )

    mock_routellm_classify.assert_called_once()


@pytest.mark.asyncio
async def test_caching_disabled_skips_redis_and_qdrant_cache(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)
    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", MagicMock())
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"caching": False}}))

    mock_qdrant_cache_get = MagicMock()
    mock_redis_get = MagicMock()
    monkeypatch.setattr(llm_service, "qdrant_cache_get", mock_qdrant_cache_get)
    monkeypatch.setattr(llm_service, "redis_get", mock_redis_get)
    monkeypatch.setattr(llm_service, "routellm_classify", MagicMock(return_value=(0.1, "routellm_mf")))
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", MagicMock(return_value="fast-groq"))
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    hooks = llm_service.GatewayHooks()
    data = {"model": "fast-groq", "messages": [{"role": "user", "content": "hi"}], "metadata": {}}
    await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"}, cache=None, data=data, call_type="completion",
    )
    mock_qdrant_cache_get.assert_not_called()
    mock_redis_get.assert_not_called()

@pytest.mark.asyncio
async def test_routing_disabled_always_picks_fast_tier(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)
    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", None)
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))
    monkeypatch.setattr(llm_service, "qdrant_cache_get", MagicMock(return_value=None))
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"routing": False}}))

    mock_routellm_classify = MagicMock(return_value=(0.9, "routellm_mf"))
    mock_pick_provider = MagicMock(return_value="fast-groq")
    monkeypatch.setattr(llm_service, "routellm_classify", mock_routellm_classify)
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq", "heavy-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", mock_pick_provider)
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    hooks = llm_service.GatewayHooks()
    data = {"model": "fast-groq", "messages": [{"role": "user", "content": "hi"}], "metadata": {}}
    await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"}, cache=None, data=data, call_type="completion",
    )
    mock_routellm_classify.assert_not_called()
    mock_pick_provider.assert_called_once_with(["fast-groq", "heavy-groq"], 0.0)

@pytest.mark.asyncio
async def test_headroom_disabled_skips_compression(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)
    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", None)
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))
    monkeypatch.setattr(llm_service, "qdrant_cache_get", MagicMock(return_value=None))
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"headroom": False}}))
    monkeypatch.setattr(llm_service, "routellm_classify", MagicMock(return_value=(0.1, "routellm_mf")))
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", MagicMock(return_value="fast-groq"))
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    mock_headroom_compress = MagicMock()
    monkeypatch.setattr(llm_service, "headroom_compress", mock_headroom_compress)
    monkeypatch.setattr(llm_service, "HEADROOM_AVAILABLE", True)

    hooks = llm_service.GatewayHooks()
    data = {"model": "fast-groq", "messages": [{"role": "user", "content": "hi"}], "metadata": {}}
    await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"}, cache=None, data=data, call_type="completion",
    )
    mock_headroom_compress.assert_not_called()

@pytest.mark.asyncio
async def test_tool_injection_disabled_skips_tool_registry_query(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)
    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    mock_qdrant = MagicMock()
    monkeypatch.setattr(llm_service, "qdrant", mock_qdrant)
    monkeypatch.setattr(llm_service, "redis_client", None)
    monkeypatch.setattr(llm_service, "memory_retrieve", MagicMock(return_value=[]))
    monkeypatch.setattr(llm_service, "qdrant_cache_get", MagicMock(return_value=None))
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"tool_injection": False}}))
    monkeypatch.setattr(llm_service, "routellm_classify", MagicMock(return_value=(0.1, "routellm_mf")))
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", MagicMock(return_value="fast-groq"))
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    hooks = llm_service.GatewayHooks()
    data = {"model": "fast-groq", "messages": [{"role": "user", "content": "hi"}], "metadata": {}}
    result = await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"}, cache=None, data=data, call_type="completion",
    )
    mock_qdrant.query_points.assert_not_called()
    assert "tools" not in result

@pytest.mark.asyncio
async def test_memory_disabled_skips_recall(monkeypatch):
    monkeypatch.setitem(llm_service.services_status, "qdrant_ready", True)
    mock_vec = MagicMock()
    mock_vec.tolist.return_value = [0.1] * 384
    mock_embedding_model = MagicMock()
    mock_embedding_model.embed.return_value = [mock_vec]
    monkeypatch.setattr(llm_service, "embedding_model", mock_embedding_model)
    monkeypatch.setattr(llm_service, "qdrant", MagicMock())
    monkeypatch.setattr(llm_service, "redis_client", None)
    monkeypatch.setattr(llm_service, "qdrant_cache_get", MagicMock(return_value=None))
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"memory": False}}))
    monkeypatch.setattr(llm_service, "routellm_classify", MagicMock(return_value=(0.1, "routellm_mf")))
    monkeypatch.setattr(llm_service, "get_available_providers", MagicMock(return_value=["fast-groq"]))
    monkeypatch.setattr(llm_service, "pick_provider", MagicMock(return_value="fast-groq"))
    monkeypatch.setattr(llm_service, "compute_routing_save", MagicMock(return_value=0.0))

    mock_memory_retrieve = MagicMock(return_value=["some fact"])
    monkeypatch.setattr(llm_service, "memory_retrieve", mock_memory_retrieve)

    hooks = llm_service.GatewayHooks()
    data = {"model": "fast-groq", "messages": [{"role": "user", "content": "hi"}], "metadata": {}}
    await hooks.async_pre_call_hook(
        user_api_key_dict={"api_key": "test-key"}, cache=None, data=data, call_type="completion",
    )
    mock_memory_retrieve.assert_not_called()

@pytest.mark.asyncio
async def test_memory_disabled_skips_extraction_write(monkeypatch):
    monkeypatch.setattr(llm_service, "load_routing_config",
                         MagicMock(return_value={"features": {"memory": False}}))
    monkeypatch.setitem(llm_service.services_status, "redis_ready", False)

    mock_extract = MagicMock()
    monkeypatch.setattr(llm_service, "memory_extract_and_store", mock_extract)
    monkeypatch.setattr(llm_service, "qdrant_cache_set", MagicMock())

    from context import RequestContext
    ctx = RequestContext(
        prompt="hi", messages=[{"role": "user", "content": "hi"}],
        tenant_id="t1", user_id="u1", vec=[0.1] * 384,
    )
    llm_service._store_ctx("trace-mem-test", ctx)

    hooks = llm_service.GatewayHooks()
    data = {"metadata": {"_tapiod_req_id": "trace-mem-test"}}
    response = {"choices": [{"message": {"content": "hello there"}}], "usage": {}}
    await hooks.async_post_call_success_hook(data, user_api_key_dict={}, response=response)
    await asyncio.sleep(0)  # let the fire-and-forget _write_memory() task run

    mock_extract.assert_not_called()
