# Pipeline Feature Toggles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add five real, functional on/off toggles (Caching, Smart Routing, Headroom, Memory, Tool Injection) to the dashboard's Config page, each backed by a `features` flag in `routing_config.json` that the gateway's request pipeline actually honors — plus a new "Prompt Injection Safety — Coming Soon" placeholder panel matching the existing Guardrails/PII Masking style.

**Architecture:** A `features` dict is added to `routing_config.json`, read fresh on every request via the existing `load_routing_config()` pattern (no restart needed). `router.py` gains a `get_enabled_features()` helper that merges the persisted dict over hardcoded defaults (all `true`), so a config missing the key — or missing individual keys — still behaves as fully-enabled. `llm_service.py`'s `async_pre_call_hook`/`async_post_call_success_hook` gain small guards at the exact point each stage already runs. The dashboard gets a new interactive toggle row component and two new panels.

**Tech Stack:** FastAPI (`backend/main.py`), LiteLLM custom hooks (`backend/tapiod_agent/llm_service.py`), plain JSON config file (`backend/routing_config.json`), Next.js/React (`frontend/src/app/config/page.tsx`).

## Global Constraints

- Feature keys, exact spelling: `caching`, `routing`, `headroom`, `memory`, `tool_injection`.
- All five default to `true` (enabled) when absent from config — a config file that predates this feature must behave exactly as it does today.
- Caching OFF = full bypass, no read and no write (matches the existing `bypass_cache` semantics already in the hook).
- Routing OFF = always resolve to the fast tier (skip RouteLLM/KNN classification), never silently escalate to heavy.
- Headroom OFF = skip context compression entirely.
- Memory OFF = skip both recall (pre-call) and extraction/write (post-call).
- Tool Injection OFF = never query the tool registry, `tools_to_inject` stays empty.
- New "Prompt Injection Safety — Coming Soon" panel, same decorative style as the existing Guardrails/PII Masking panels (`COMING_SOON_TOGGLE`, `opacity-70`, "Coming Soon" badge), with exactly these three item labels: "Detect injected instructions in user input", "Detect jailbreak attempts", "Sanitize tool/RAG content before it reaches the model".
- No changes to the existing Guardrails or PII Masking panels — they're already correct.
- Toggling a feature takes effect on the next request, no server restart (same as the existing threshold sliders).

---

### Task 1: Config schema + `get_enabled_features()` helper

**Files:**
- Modify: `backend/routing_config.json`
- Modify: `backend/router.py:31-42` (the `load_routing_config()` function and its fallback dict)
- Test: `backend/tests/unit/test_router.py`

**Interfaces:**
- Produces: `router.DEFAULT_FEATURES: dict[str, bool]` and `router.get_enabled_features(config: dict) -> dict[str, bool]` — used by Tasks 2, 3, and 4.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/unit/test_router.py`:

```python
def test_get_enabled_features_defaults_all_true():
    from router import get_enabled_features
    assert get_enabled_features({}) == {
        "caching": True, "routing": True, "headroom": True,
        "memory": True, "tool_injection": True,
    }

def test_get_enabled_features_merges_partial_override():
    from router import get_enabled_features
    result = get_enabled_features({"features": {"caching": False}})
    assert result["caching"] is False
    assert result["routing"] is True
    assert result["headroom"] is True
    assert result["memory"] is True
    assert result["tool_injection"] is True

def test_load_routing_config_fallback_includes_features(monkeypatch):
    import router
    monkeypatch.setattr(router, "_CONFIG_PATH", "/nonexistent/path/routing_config.json")
    config = router.load_routing_config()
    assert config["features"] == router.DEFAULT_FEATURES
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_router.py -k "enabled_features or fallback_includes_features" -v`
Expected: FAIL with `ImportError: cannot import name 'get_enabled_features'` (or `AttributeError: module 'router' has no attribute 'DEFAULT_FEATURES'`)

- [ ] **Step 3: Add `DEFAULT_FEATURES` and `get_enabled_features()` to `router.py`**

In `backend/router.py`, immediately before `def load_routing_config() -> dict:` (currently line 31), add:

```python
DEFAULT_FEATURES = {
    "caching": True,
    "routing": True,
    "headroom": True,
    "memory": True,
    "tool_injection": True,
}


def get_enabled_features(config: dict) -> dict:
    """Merge a config's "features" dict over the defaults, so a config file
    that predates this feature (or only overrides one flag) still behaves
    as if every other feature is enabled."""
    return {**DEFAULT_FEATURES, **config.get("features", {})}
```

- [ ] **Step 4: Add `"features"` to the fallback dict inside `load_routing_config()`**

Current (`backend/router.py:31-42`):

```python
def load_routing_config() -> dict:
    try:
        with open(_CONFIG_PATH) as f:
            return json.load(f)
    except Exception:
        return {
            "complexity_threshold": 0.5,
            "cache_similarity_threshold": 0.85,
            "cache_keyword_overlap_threshold": 0.6,
            "cache_ttl_seconds": 3600,
            "tiers": {"fast": ["fast-groq"], "heavy": ["heavy-groq"]},
        }
```

Change to:

```python
def load_routing_config() -> dict:
    try:
        with open(_CONFIG_PATH) as f:
            return json.load(f)
    except Exception:
        return {
            "complexity_threshold": 0.5,
            "cache_similarity_threshold": 0.85,
            "cache_keyword_overlap_threshold": 0.6,
            "cache_ttl_seconds": 3600,
            "features": dict(DEFAULT_FEATURES),
            "tiers": {"fast": ["fast-groq"], "heavy": ["heavy-groq"]},
        }
```

- [ ] **Step 5: Add `"features"` to the real `routing_config.json`**

Current `backend/routing_config.json`:

```json
{
  "complexity_threshold": 0.5,
  "cache_similarity_threshold": 0.85,
  "cache_keyword_overlap_threshold": 0.6,
  "cache_ttl_seconds": 3600,
  "tiers": {
    "fast": [
      "fast-openai",
      "fast-groq",
      "fast-gemini",
      "fast-anthropic"
    ],
    "heavy": [
      "heavy-openai",
      "heavy-groq",
      "heavy-gemini",
      "heavy-anthropic"
    ]
  }
}
```

Change to:

```json
{
  "complexity_threshold": 0.5,
  "cache_similarity_threshold": 0.85,
  "cache_keyword_overlap_threshold": 0.6,
  "cache_ttl_seconds": 3600,
  "features": {
    "caching": true,
    "routing": true,
    "headroom": true,
    "memory": true,
    "tool_injection": true
  },
  "tiers": {
    "fast": [
      "fast-openai",
      "fast-groq",
      "fast-gemini",
      "fast-anthropic"
    ],
    "heavy": [
      "heavy-openai",
      "heavy-groq",
      "heavy-gemini",
      "heavy-anthropic"
    ]
  }
}
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_router.py -v`
Expected: all PASS (including the 3 new ones), no regressions in existing `test_router.py` tests.

- [ ] **Step 7: Run the full unit suite to check for collateral damage**

Run: `cd backend && venv/bin/python -m pytest tests/unit -q`
Expected: all PASS.

- [ ] **Step 8: Commit**

```bash
git add backend/router.py backend/routing_config.json backend/tests/unit/test_router.py
git commit -m "feat: add feature-flag config schema and get_enabled_features() helper"
```

---

### Task 2: Pre-call hook guards — caching, routing, headroom, tool injection

**Files:**
- Modify: `backend/tapiod_agent/llm_service.py:41` (import line), `:110-111` (config load), `:167` (bypass_cache), `:180` (redundant config load), `:251-254` (redundant config load), `:294-311` (routing branch), `:314-317` (headroom branch), `:334` (bypass_tool_inject)
- Test: `backend/tests/unit/test_llm_service.py`

**Interfaces:**
- Consumes: `get_enabled_features(config: dict) -> dict[str, bool]` from Task 1.
- Produces: nothing new consumed by later tasks (Task 3 edits different, non-overlapping lines in the same file).

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/unit/test_llm_service.py` (same file, same monkeypatch conventions as the existing `test_raw_mode_skips_cache_routing_headroom_and_tools`):

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_llm_service.py -v`
Expected: the 4 new tests FAIL (features aren't read/honored yet — `qdrant_cache_get`/`redis_get` still get called, `pick_provider` still gets called with the real complexity score, `headroom_compress` still runs, `qdrant.query_points` still runs for tool registry). The 2 pre-existing tests in this file still PASS.

- [ ] **Step 3: Add `get_enabled_features` to the router import**

Current (`backend/tapiod_agent/llm_service.py:41`):

```python
from router import routellm_classify, knn_classify, pick_provider, compute_routing_save, get_available_providers, get_verified_providers, load_routing_config, get_costliest_available_model
```

Change to:

```python
from router import routellm_classify, knn_classify, pick_provider, compute_routing_save, get_available_providers, get_verified_providers, load_routing_config, get_costliest_available_model, get_enabled_features
```

- [ ] **Step 4: Load config/features once, near the top of `async_pre_call_hook`**

Current (`backend/tapiod_agent/llm_service.py:110-111`):

```python
        model = data.get("model") or "heavy-groq"
        raw_mode = data.get("metadata", {}).get("raw_mode", False)
```

Change to:

```python
        model = data.get("model") or "heavy-groq"
        raw_mode = data.get("metadata", {}).get("raw_mode", False)
        config = load_routing_config()
        features = get_enabled_features(config)
```

- [ ] **Step 5: Add the caching guard to `bypass_cache`**

Current (`backend/tapiod_agent/llm_service.py:167`):

```python
        bypass_cache = data.get("metadata", {}).get("bypass_cache", False) or raw_mode or has_tool_result
```

Change to:

```python
        bypass_cache = (data.get("metadata", {}).get("bypass_cache", False) or raw_mode
                         or has_tool_result or not features["caching"])
```

- [ ] **Step 6: Remove the now-redundant `config = load_routing_config()` calls**

`config` is already loaded once in Step 4 — remove the two later reloads so all three sections (`bypass_cache` regenerate-purge, L2 qdrant cache) share the same dict.

In the "Explicit bypass (regenerate)" block, current:

```python
            if qdrant is not None:
                try:
                    config = load_routing_config()
                    threshold = config.get("cache_similarity_threshold", 0.85)
```

Change to:

```python
            if qdrant is not None:
                try:
                    threshold = config.get("cache_similarity_threshold", 0.85)
```

In the "L2: Qdrant semantic cache" block, current:

```python
        # --- L2: Qdrant semantic cache ---
        if not bypass_cache:
            config = load_routing_config()
            threshold = config.get("cache_similarity_threshold", 0.85)
            keyword_threshold = config.get("cache_keyword_overlap_threshold", 0.6)
```

Change to:

```python
        # --- L2: Qdrant semantic cache ---
        if not bypass_cache:
            threshold = config.get("cache_similarity_threshold", 0.85)
            keyword_threshold = config.get("cache_keyword_overlap_threshold", 0.6)
```

- [ ] **Step 7: Add the routing guard**

Current (`backend/tapiod_agent/llm_service.py:294-311`):

```python
        # --- RouteLLM MF routing (falls back to KNN if RouteLLM unavailable) ---
        if raw_mode:
            chosen = model
            ctx.provider_model = chosen
            ctx.record("router", "skipped (raw_mode)", 0.0)
        else:
            t0 = time.perf_counter()
            complexity, router_name = routellm_classify(prompt, qdrant=qdrant, vec=vec)
            available = get_available_providers()
            chosen = pick_provider(available, complexity)
            route_ms = seconds_to_ms(time.perf_counter() - t0)
            ctx.complexity_score = complexity
            ctx.provider_model = chosen
            ctx.routing_saved_usd = compute_routing_save(
                chosen, get_verified_providers(),
                int(len(prompt.split()) * 1.3), 150
            )
            ctx.record(router_name, f"{chosen} (score {complexity:.2f})", route_ms)
        data["model"] = chosen
```

Change to:

```python
        # --- RouteLLM MF routing (falls back to KNN if RouteLLM unavailable) ---
        if raw_mode:
            chosen = model
            ctx.provider_model = chosen
            ctx.record("router", "skipped (raw_mode)", 0.0)
        elif not features["routing"]:
            t0 = time.perf_counter()
            available = get_available_providers()
            chosen = pick_provider(available, 0.0)  # 0.0 always resolves the fast tier
            route_ms = seconds_to_ms(time.perf_counter() - t0)
            ctx.provider_model = chosen
            ctx.routing_saved_usd = compute_routing_save(
                chosen, get_verified_providers(),
                int(len(prompt.split()) * 1.3), 150
            )
            ctx.record("router", f"{chosen} (routing disabled)", route_ms)
        else:
            t0 = time.perf_counter()
            complexity, router_name = routellm_classify(prompt, qdrant=qdrant, vec=vec)
            available = get_available_providers()
            chosen = pick_provider(available, complexity)
            route_ms = seconds_to_ms(time.perf_counter() - t0)
            ctx.complexity_score = complexity
            ctx.provider_model = chosen
            ctx.routing_saved_usd = compute_routing_save(
                chosen, get_verified_providers(),
                int(len(prompt.split()) * 1.3), 150
            )
            ctx.record(router_name, f"{chosen} (score {complexity:.2f})", route_ms)
        data["model"] = chosen
```

- [ ] **Step 8: Add the headroom guard**

Current (`backend/tapiod_agent/llm_service.py:314-317`):

```python
        # --- Headroom compression ---
        if raw_mode:
            ctx.record("headroom", "skipped (raw_mode)", 0.0)
        elif HEADROOM_AVAILABLE:
```

Change to:

```python
        # --- Headroom compression ---
        if raw_mode:
            ctx.record("headroom", "skipped (raw_mode)", 0.0)
        elif not features["headroom"]:
            ctx.record("headroom", "skipped (disabled)", 0.0)
        elif HEADROOM_AVAILABLE:
```

- [ ] **Step 9: Add the tool-injection guard**

Current (`backend/tapiod_agent/llm_service.py:334`):

```python
        bypass_tool_inject = data.get("metadata", {}).get("bypass_tool_inject", False) or raw_mode
```

Change to:

```python
        bypass_tool_inject = (data.get("metadata", {}).get("bypass_tool_inject", False)
                               or raw_mode or not features["tool_injection"])
```

- [ ] **Step 10: Run tests to verify they pass**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_llm_service.py -v`
Expected: all 6 tests PASS (2 pre-existing + 4 new).

- [ ] **Step 11: Run the full unit suite**

Run: `cd backend && venv/bin/python -m pytest tests/unit -q`
Expected: all PASS.

- [ ] **Step 12: Commit**

```bash
git add backend/tapiod_agent/llm_service.py backend/tests/unit/test_llm_service.py
git commit -m "feat: honor caching/routing/headroom/tool_injection feature toggles in pre_call_hook"
```

---

### Task 3: Memory toggle — recall (pre-call) and extraction (post-call)

**Files:**
- Modify: `backend/tapiod_agent/llm_service.py:281-292` (memory recall block), `:372-376` (start of `async_post_call_success_hook`), `:431-432` (`_write_memory` dispatch)
- Test: `backend/tests/unit/test_llm_service.py`

**Interfaces:**
- Consumes: `get_enabled_features` (Task 1), `features` variable already computed per-request in `async_pre_call_hook` (Task 2). `async_post_call_success_hook` needs its own `features` lookup since it's a separate hook invocation with its own `data`/`config`.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/unit/test_llm_service.py`:

```python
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

    mock_extract.assert_not_called()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_llm_service.py -k memory_disabled -v`
Expected: FAIL — `mock_memory_retrieve` and `mock_extract` are still called (memory isn't gated yet).

- [ ] **Step 3: Guard the pre-call memory recall block**

Current (`backend/tapiod_agent/llm_service.py:281-292`):

```python
        # --- Memory recall ---
        t0 = time.perf_counter()
        facts = memory_retrieve(qdrant, vec, user_id, tenant_id)
        mem_ms = seconds_to_ms(time.perf_counter() - t0)
        if facts:
            ctx.injected_memories = facts
            ctx.memory_tokens_saved = estimate_memory_tokens_saved(facts)
            block = build_memory_system_block(facts)
            messages[0]["content"] += block
            ctx.record("memory_recall", f"{len(facts)} facts recalled", mem_ms)
        else:
            ctx.record("memory_recall", "none", mem_ms)
```

Change to:

```python
        # --- Memory recall ---
        if not features["memory"]:
            ctx.record("memory_recall", "skipped (disabled)", 0.0)
        else:
            t0 = time.perf_counter()
            facts = memory_retrieve(qdrant, vec, user_id, tenant_id)
            mem_ms = seconds_to_ms(time.perf_counter() - t0)
            if facts:
                ctx.injected_memories = facts
                ctx.memory_tokens_saved = estimate_memory_tokens_saved(facts)
                block = build_memory_system_block(facts)
                messages[0]["content"] += block
                ctx.record("memory_recall", f"{len(facts)} facts recalled", mem_ms)
            else:
                ctx.record("memory_recall", "none", mem_ms)
```

- [ ] **Step 4: Load features at the start of `async_post_call_success_hook`**

Current (`backend/tapiod_agent/llm_service.py:372-376`):

```python
    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        req_id = data.get("metadata", {}).get("_tapiod_req_id")
        ctx: Optional[RequestContext] = _ctx_store.get(req_id) if req_id else None
        if ctx is None:
            return response
```

Change to:

```python
    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        req_id = data.get("metadata", {}).get("_tapiod_req_id")
        ctx: Optional[RequestContext] = _ctx_store.get(req_id) if req_id else None
        if ctx is None:
            return response

        features = get_enabled_features(load_routing_config())
```

- [ ] **Step 5: Guard the `_write_memory()` dispatch**

Current (`backend/tapiod_agent/llm_service.py:431-432`):

```python
        asyncio.create_task(_write_cache())
        asyncio.create_task(_write_memory())
```

Change to:

```python
        asyncio.create_task(_write_cache())
        if features["memory"]:
            asyncio.create_task(_write_memory())
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_llm_service.py -v`
Expected: all 8 tests PASS (2 pre-existing + 4 from Task 2 + 2 new).

- [ ] **Step 7: Run the full unit suite**

Run: `cd backend && venv/bin/python -m pytest tests/unit -q`
Expected: all PASS.

- [ ] **Step 8: Commit**

```bash
git add backend/tapiod_agent/llm_service.py backend/tests/unit/test_llm_service.py
git commit -m "feat: honor memory feature toggle for both recall and extraction"
```

---

### Task 4: API — accept `features` in `PATCH /api/config/thresholds`

**Files:**
- Modify: `backend/main.py:57-61` (router import), `:1135-1147` (`update_thresholds` endpoint)
- Test: `backend/tests/unit/test_thresholds_endpoint.py` (new file)

**Interfaces:**
- Consumes: `DEFAULT_FEATURES` from `router.py` (Task 1).
- Produces: `PATCH /api/config/thresholds` now also accepts `{"features": {"caching": false, ...}}` in the request body, merging only the keys present (unknown keys silently ignored) into the persisted config's `features` dict, defaulting it first if absent.

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/unit/test_thresholds_endpoint.py`:

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))
from fastapi.testclient import TestClient

def test_update_thresholds_updates_one_feature_flag(monkeypatch):
    import main
    from router import DEFAULT_FEATURES
    saved = {}
    monkeypatch.setattr(main, "load_routing_config",
                         lambda: {"complexity_threshold": 0.5, "features": dict(DEFAULT_FEATURES)})
    monkeypatch.setattr(main, "save_routing_config", lambda cfg: saved.update(cfg))

    client = TestClient(main.app)
    resp = client.patch("/api/config/thresholds", json={"features": {"caching": False}})

    assert resp.status_code == 200
    body = resp.json()
    assert body["features"]["caching"] is False
    assert body["features"]["routing"] is True  # untouched flags stay at their prior value
    assert saved["features"]["caching"] is False

def test_update_thresholds_ignores_unknown_feature_keys(monkeypatch):
    import main
    from router import DEFAULT_FEATURES
    monkeypatch.setattr(main, "load_routing_config",
                         lambda: {"features": dict(DEFAULT_FEATURES)})
    monkeypatch.setattr(main, "save_routing_config", lambda cfg: None)

    client = TestClient(main.app)
    resp = client.patch("/api/config/thresholds", json={"features": {"not_a_real_feature": False}})

    assert resp.status_code == 200
    assert "not_a_real_feature" not in resp.json()["features"]

def test_update_thresholds_defaults_features_when_absent_from_stored_config(monkeypatch):
    import main
    from router import DEFAULT_FEATURES
    saved = {}
    # Simulates a config file saved before this feature existed (no "features" key at all).
    monkeypatch.setattr(main, "load_routing_config", lambda: {"complexity_threshold": 0.5})
    monkeypatch.setattr(main, "save_routing_config", lambda cfg: saved.update(cfg))

    client = TestClient(main.app)
    resp = client.patch("/api/config/thresholds", json={"features": {"headroom": False}})

    assert resp.status_code == 200
    body = resp.json()
    assert body["features"]["headroom"] is False
    assert body["features"]["caching"] is True  # defaulted, not missing
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_thresholds_endpoint.py -v`
Expected: FAIL — response body has no `"features"` key at all yet (`KeyError`/`assert None is False`-style failures).

- [ ] **Step 3: Import `DEFAULT_FEATURES` in `main.py`**

Current (`backend/main.py:57-61`):

```python
from router import (routellm_classify, knn_classify, pick_provider,
                    get_available_providers, compute_routing_save,
                    load_routing_config, save_routing_config,
                    get_costliest_available_model,
                    validate_provider_key, set_provider_verified)
```

Change to:

```python
from router import (routellm_classify, knn_classify, pick_provider,
                    get_available_providers, compute_routing_save,
                    load_routing_config, save_routing_config,
                    get_costliest_available_model,
                    validate_provider_key, set_provider_verified,
                    DEFAULT_FEATURES)
```

- [ ] **Step 4: Extend `update_thresholds` to merge `features`**

Current (`backend/main.py:1135-1147`):

```python
@app.patch("/api/config/thresholds")
def update_thresholds(body: dict):
    config = load_routing_config()
    if "complexity_threshold" in body:
        config["complexity_threshold"] = float(body["complexity_threshold"])
    if "cache_similarity_threshold" in body:
        config["cache_similarity_threshold"] = float(body["cache_similarity_threshold"])
    if "cache_keyword_overlap_threshold" in body:
        config["cache_keyword_overlap_threshold"] = float(body["cache_keyword_overlap_threshold"])
    if "cache_ttl_seconds" in body:
        config["cache_ttl_seconds"] = int(body["cache_ttl_seconds"])
    save_routing_config(config)
    return config
```

Change to:

```python
@app.patch("/api/config/thresholds")
def update_thresholds(body: dict):
    config = load_routing_config()
    if "complexity_threshold" in body:
        config["complexity_threshold"] = float(body["complexity_threshold"])
    if "cache_similarity_threshold" in body:
        config["cache_similarity_threshold"] = float(body["cache_similarity_threshold"])
    if "cache_keyword_overlap_threshold" in body:
        config["cache_keyword_overlap_threshold"] = float(body["cache_keyword_overlap_threshold"])
    if "cache_ttl_seconds" in body:
        config["cache_ttl_seconds"] = int(body["cache_ttl_seconds"])
    if "features" in body and isinstance(body["features"], dict):
        config.setdefault("features", dict(DEFAULT_FEATURES))
        for key, value in body["features"].items():
            if key in DEFAULT_FEATURES:
                config["features"][key] = bool(value)
    save_routing_config(config)
    return config
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `cd backend && venv/bin/python -m pytest tests/unit/test_thresholds_endpoint.py -v`
Expected: all 3 PASS.

- [ ] **Step 6: Run the full unit suite**

Run: `cd backend && venv/bin/python -m pytest tests/unit -q`
Expected: all PASS.

- [ ] **Step 7: Commit**

```bash
git add backend/main.py backend/tests/unit/test_thresholds_endpoint.py
git commit -m "feat: accept features dict in PATCH /api/config/thresholds"
```

---

### Task 5: Frontend — Pipeline Features panel + Prompt Injection Safety placeholder

**Files:**
- Modify: `frontend/src/app/config/page.tsx`

**Interfaces:**
- Consumes: `GET /api/config/tiers` (already returns the full config dict including `features`, unchanged endpoint), `PATCH /api/config/thresholds` accepting `{"features": {...}}` (Task 4).

- [ ] **Step 1: Widen the `tiers` state type and `SliderRow`'s prop type to accommodate the nested `features` dict**

Current (`frontend/src/app/config/page.tsx`, in the `Config` component):

```tsx
  const [tiers, setTiers]             = useState<Record<string, number> | null>(null);
```

Change to:

```tsx
  const [tiers, setTiers]             = useState<Record<string, any> | null>(null);
```

Current (`SliderRow` component props):

```tsx
const SliderRow = ({
  label, configKey, min, max, step, unit, tiers, updateThreshold,
}: {
  label: string; configKey: string; min: number; max: number; step: number; unit: string;
  tiers: Record<string, number> | null; updateThreshold: (key: string, val: number) => void;
}) => {
```

Change the `tiers` prop type to:

```tsx
const SliderRow = ({
  label, configKey, min, max, step, unit, tiers, updateThreshold,
}: {
  label: string; configKey: string; min: number; max: number; step: number; unit: string;
  tiers: Record<string, any> | null; updateThreshold: (key: string, val: number) => void;
}) => {
```

- [ ] **Step 2: Add the `ToggleRow` component**

Immediately after the `SliderRow` component definition (before `export default function Config()`), add:

```tsx
const ToggleRow = ({
  label, featureKey, features, updateFeature,
}: {
  label: string; featureKey: string;
  features: Record<string, boolean> | undefined; updateFeature: (key: string, val: boolean) => void;
}) => {
  const enabled = features?.[featureKey] ?? true;
  return (
    <div className="flex items-center justify-between gap-6">
      <span className="text-sm text-[var(--text-secondary)]">{label}</span>
      <button
        role="switch"
        aria-checked={enabled}
        onClick={() => updateFeature(featureKey, !enabled)}
        className={`w-10 h-5 rounded-full border transition-colors relative shrink-0 ${
          enabled
            ? "bg-[var(--accent-purple)] border-[var(--accent-purple)]"
            : "bg-white/10 border-white/10"
        }`}
      >
        <span
          className={`absolute top-0.5 left-0.5 w-3.5 h-3.5 rounded-full bg-white transition-transform ${
            enabled ? "translate-x-5" : "translate-x-0"
          }`}
        />
      </button>
    </div>
  );
};
```

- [ ] **Step 3: Add the `updateFeature` function next to `updateThreshold`**

Current:

```tsx
  const updateThreshold = async (key: string, value: number) => {
    await fetch("/api/config/thresholds", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [key]: value }),
    });
    await fetchAll();
  };
```

Add immediately after it:

```tsx
  const updateFeature = async (key: string, value: boolean) => {
    await fetch("/api/config/thresholds", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ features: { [key]: value } }),
    });
    await fetchAll();
  };
```

- [ ] **Step 4: Add the "Pipeline Features" panel**

Immediately after the closing `</div>` of the "Thresholds" panel (the one containing the three `SliderRow`s) and before the "Guardrails — Coming Soon" panel comment, add:

```tsx
      {/* Pipeline Features */}
      <div className="glass-panel p-6 flex flex-col gap-4">
        <h2 className="text-sm font-semibold uppercase tracking-widest text-[var(--text-secondary)]">
          Pipeline Features
        </h2>
        <ToggleRow label="Semantic caching (Redis + Qdrant)" featureKey="caching" features={tiers?.features} updateFeature={updateFeature} />
        <ToggleRow label="Smart routing (RouteLLM complexity classification)" featureKey="routing" features={tiers?.features} updateFeature={updateFeature} />
        <ToggleRow label="Headroom context compression" featureKey="headroom" features={tiers?.features} updateFeature={updateFeature} />
        <ToggleRow label="Memory recall & extraction" featureKey="memory" features={tiers?.features} updateFeature={updateFeature} />
        <ToggleRow label="Dynamic tool injection" featureKey="tool_injection" features={tiers?.features} updateFeature={updateFeature} />
        <p className="text-xs text-[var(--text-muted)] mt-1">
          Turning a feature off takes effect on the next request, no restart needed.
        </p>
      </div>
```

- [ ] **Step 5: Add the "Prompt Injection Safety — Coming Soon" panel**

Immediately after the closing `</div>` of the "PII Masking — Coming Soon" panel (the last panel in the file, right before the component's final closing tags), add:

```tsx
      {/* Prompt Injection Safety — Coming Soon */}
      <div className="glass-panel p-6 flex flex-col gap-4 opacity-70">
        <h2 className="text-sm font-semibold uppercase tracking-widest text-[var(--text-secondary)] flex items-center gap-2">
          <Lock size={14} /> Prompt Injection Safety
          <span className="text-xs bg-white/10 rounded px-2 py-0.5 ml-1">Coming Soon</span>
        </h2>
        <COMING_SOON_TOGGLE label="Detect injected instructions in user input" />
        <COMING_SOON_TOGGLE label="Detect jailbreak attempts" />
        <COMING_SOON_TOGGLE label="Sanitize tool/RAG content before it reaches the model" />
      </div>
```

- [ ] **Step 6: Type-check and lint**

Run: `cd frontend && npm run lint`
Expected: no new errors (pre-existing warnings in `Sidebar.tsx` are unrelated and may remain).

Run: `cd frontend && npm run build`
Expected: `✓ Compiled successfully`, `Finished TypeScript` with no errors, all routes listed including `/config`.

- [ ] **Step 7: Manual verification**

With the backend running (`backend/main.py` on port 4001, `litellm` proxy on port 4000) and `npm run dev` serving the frontend on port 3000:
1. Open `http://localhost:3000/config`.
2. Confirm the new "Pipeline Features" panel renders between "Thresholds" and "Guardrails", with all 5 toggles showing enabled (purple/on) by default.
3. Click the "Smart routing" toggle off. Confirm the dashboard doesn't error, and a follow-up `GET /api/config/tiers` (e.g. via browser devtools network tab, or by refreshing the page) shows `features.routing: false` persisted.
4. Confirm the new "Prompt Injection Safety — Coming Soon" panel renders after "PII Masking", styled identically (dimmed, disabled toggles, "Coming Soon" badge).
5. Toggle "Smart routing" back on before moving on, so the dashboard is left in its normal all-enabled state.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/app/config/page.tsx
git commit -m "feat: add Pipeline Features toggle panel and Prompt Injection Safety placeholder"
```

---

## Final Verification

- [ ] Run `cd backend && venv/bin/python -m pytest tests/unit -q` — all tests pass (Task 1: +3, Task 2: +4, Task 3: +2, Task 4: +3 = 12 new tests on top of the pre-existing 55).
- [ ] Run `cd frontend && npm run build` — clean build, no new type errors.
- [ ] Restart both backend servers (`litellm` on 4000 picks up `llm_service.py`/`router.py` changes; `uvicorn main:app` on 4001 picks up `main.py` changes) and confirm `/api/config/tiers` returns a `features` key with all 5 flags.
- [ ] Live smoke test: toggle caching off via the dashboard, send a repeat prompt through `/api/agent/chat/completions`, confirm `_tapiod_trace.cache_source` is empty even for an exact repeat. Toggle it back on afterward.
