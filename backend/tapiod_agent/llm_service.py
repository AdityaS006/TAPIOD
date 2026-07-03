import json
import time
import uuid
import os
import asyncio
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent.parent / ".env", override=False)

import asyncpg
import httpx
import redis as redis_lib
from fastembed import TextEmbedding
from litellm.integrations.custom_logger import CustomLogger
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct, Filter, FieldCondition, MatchValue

try:
    from headroom import compress as headroom_compress
    HEADROOM_AVAILABLE = True
except Exception:
    HEADROOM_AVAILABLE = False

_HEADROOM_MODEL_MAP = {
    "fast-groq":       "gpt-4o-mini",
    "heavy-groq":      "gpt-4o",
    "fast-openai":     "gpt-4o-mini",
    "heavy-openai":    "gpt-4o",
    "fast-anthropic":  "gpt-4o-mini",
    "heavy-anthropic": "claude-opus-4-20250514",
    "fast-gemini":     "gpt-4o-mini",
    "heavy-gemini":    "gpt-4o",
}

from cache import redis_get, redis_set, redis_cache_key, qdrant_cache_get, qdrant_cache_set
from memory import memory_retrieve, build_memory_system_block, memory_extract_and_store
from router import routellm_classify, knn_classify, pick_provider, compute_routing_save, get_available_providers, get_verified_providers, load_routing_config, get_costliest_available_model, get_enabled_features
from cost import estimate_cache_save, estimate_memory_tokens_saved, seconds_to_ms
from context import RequestContext
from tapiod_agent.detector import execute_tool, MOCK_TOOLS

DB_DSN     = os.getenv("DATABASE_URL", "postgresql://litellm:litellm_password@localhost:5432/litellm_logs")
QDRANT_URL = os.getenv("QDRANT_URL",   "http://localhost:6333")
LITELLM_PROXY_URL = os.getenv("LITELLM_PROXY_URL", "http://localhost:4000")
LAST_TOOLS_PATH = Path(__file__).parent.parent / "last_tools.json"

qdrant: Optional[QdrantClient] = None
embedding_model: Optional[TextEmbedding] = None
redis_client: Optional[redis_lib.Redis] = None
services_status = {"qdrant_ready": False, "redis_ready": False}

# Store RequestContext objects keyed by request ID to avoid JSON serialization issues
_ctx_store: dict[str, RequestContext] = {}

import threading
import time

def init_qdrant_proxy():
    global qdrant, embedding_model
    for attempt in range(12):
        try:
            print(f"[LiteLLM Proxy] Initializing Qdrant + FastEmbed (attempt {attempt+1})...")
            qdrant = QdrantClient(url=QDRANT_URL)
            embedding_model = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
            services_status["qdrant_ready"] = True
            print("[LiteLLM Proxy] Qdrant initialized successfully.")
            break
        except Exception as e:
            print(f"[LiteLLM Proxy] Qdrant init error: {e}. Retrying in 5s...")
            time.sleep(5)

def init_redis_proxy():
    global redis_client
    try:
        redis_client = redis_lib.Redis(host="localhost", port=6379, decode_responses=True)
        redis_client.ping()
        services_status["redis_ready"] = True
        print("[LiteLLM Proxy] Redis connected successfully.")
    except Exception as e:
        print(f"[LiteLLM Proxy] Redis connection failed: {e}")

threading.Thread(target=init_qdrant_proxy, daemon=True).start()
threading.Thread(target=init_redis_proxy, daemon=True).start()

def _store_ctx(req_id: str, ctx: RequestContext):
    _ctx_store[req_id] = ctx

def _pop_ctx(req_id: str) -> Optional[RequestContext]:
    return _ctx_store.pop(req_id, None)


class GatewayHooks(CustomLogger):
    def __init__(self):
        super().__init__()

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        messages = data.get("messages", [])
        if not messages:
            return data

        # --- Extract IDs ---
        api_key = (getattr(user_api_key_dict, "api_key", None)
                   or (user_api_key_dict.get("api_key", "") if isinstance(user_api_key_dict, dict) else ""))
        tenant_id = hashlib.sha256(api_key.encode()).hexdigest() if api_key else "default_tenant"
        user_id = data.pop("user_id", None) or data.get("user") or tenant_id
        model = data.get("model") or "heavy-groq"
        raw_mode = data.get("metadata", {}).get("raw_mode", False)
        config = load_routing_config()
        features = get_enabled_features(config)

        # --- Inject system prompt ---
        system_msg = {
            "role": "system",
            "content": (
                "You are TAPIOD, an advanced autonomous agent. You have dynamic access to "
                "external tools and real-time APIs. Trust your previous messages — if you "
                "fetched data via a tool in a prior turn, do not apologize for it."
            ),
        }
        if messages[0].get("role") != "system":
            messages.insert(0, system_msg)
        else:
            messages[0]["content"] = system_msg["content"] + "\n\n" + messages[0].get("content", "")

        prompt = messages[-1].get("content", "") if isinstance(messages[-1], dict) else ""
        has_tool_result = any(isinstance(m, dict) and m.get("role") == "tool" for m in messages)

        # --- Embed ONCE (wait up to 15s for Qdrant to finish initializing on cold start) ---
        vec = []
        embed_ms = 0.0
        if prompt and not services_status.get("qdrant_ready"):
            deadline = time.time() + 15
            while not services_status.get("qdrant_ready") and time.time() < deadline:
                await asyncio.sleep(0.5)
        if qdrant is not None and embedding_model is not None and prompt:
            t0 = time.perf_counter()
            try:
                vec = list(embedding_model.embed([prompt]))[0].tolist()
                embed_ms = seconds_to_ms(time.perf_counter() - t0)
            except Exception:
                pass

        trace_id = (data.get("metadata") or {}).get("_tapiod_trace_id", "")
        # Tool-continuation calls share trace_id with the turn that triggered the
        # tool. Seed this turn's pipeline with that turn's steps so the trace
        # shown to the client covers the whole round trip, instead of only this
        # turn (which intentionally skips tool re-selection and would otherwise
        # silently overwrite the original tool_select entry in the Redis side-channel).
        prior_ctx = _ctx_store.get(trace_id) if trace_id else None
        ctx = RequestContext(
            prompt=prompt, messages=messages,
            tenant_id=tenant_id, user_id=user_id, vec=vec,
        )
        ctx._trace_id = trace_id
        if prior_ctx is not None:
            ctx.pipeline_trace = list(prior_ctx.pipeline_trace)
        if embed_ms > 0:
            ctx.record("embed", f"384-dim in {embed_ms:.1f}ms", embed_ms)
        else:
            ctx.record("embed", "skipped", 0.0)

        # After a tool call, messages[-1] is the tool's raw output (not the user's
        # question), so its embedding is meaningless for cache matching and a hit
        # would serve a cached answer that predates this turn's actual tool result.
        bypass_cache = (data.get("metadata", {}).get("bypass_cache", False) or raw_mode
                         or has_tool_result or not features["caching"])
        if not vec:
            bypass_cache = True

        # Explicit bypass (regenerate): purge stale entries so the fresh LLM answer replaces them
        if data.get("metadata", {}).get("bypass_cache", False) and vec:
            if services_status["redis_ready"] and redis_client:
                try:
                    redis_client.delete(redis_cache_key(tenant_id, messages))
                except Exception:
                    pass
            if qdrant is not None:
                try:
                    threshold = config.get("cache_similarity_threshold", 0.85)
                    resp = qdrant.query_points(
                        collection_name="semantic_cache_384",
                        query=vec,
                        query_filter=Filter(
                            must=[FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id))]
                        ),
                        limit=5,
                    )
                    stale_ids = [p.id for p in resp.points if p.score > threshold]
                    if stale_ids:
                        qdrant.delete(collection_name="semantic_cache_384", points_selector=stale_ids)
                        print(f"[Cache] Purged {len(stale_ids)} stale point(s) for regenerate")
                except Exception:
                    pass

        async def _write_cache_hit_trace(ctx: RequestContext, redis_trace_id: str):
            """Write trace to Postgres and Redis for cache hits.
            post_call_success_hook never fires for mock_response returns, so we write here."""
            ctx.compute_total_saved()
            latency = time.perf_counter() - ctx.req_start
            trace_dict = ctx.to_trace_dict()
            # Write trace to Redis side-channel so the agent endpoint can attach it to the response
            if redis_trace_id and redis_client and services_status["redis_ready"]:
                try:
                    redis_client.setex(f"tapiod:trace:{redis_trace_id}", 10, json.dumps(trace_dict))
                except Exception:
                    pass
            try:
                conn = await asyncpg.connect(DB_DSN)
                await conn.execute(
                    '''INSERT INTO requests_log
                       (timestamp, tenant_id, user_id, latency, model, provider,
                        tokens, prompt_tokens, completion_tokens, cost, actual_cost_usd,
                        cache_hit, cache_source, cache_saved_usd, routing_saved_usd,
                        memory_tokens_saved, total_saved_usd, blocked, pipeline_trace)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)''',
                    datetime.now(), ctx.tenant_id, ctx.user_id,
                    latency, "cached", ctx.cache_source,
                    0, 0, 0, 0.0, 0.0,
                    True, ctx.cache_source, ctx.cache_saved_usd, 0.0,
                    0, ctx.total_saved_usd, False,
                    json.dumps(ctx.pipeline_trace),
                )
                await conn.close()
            except Exception as e:
                print(f"DB log error (cache hit): {e}")

        # --- L1: Redis exact cache ---
        if not bypass_cache and services_status["redis_ready"] and redis_client:
            t0 = time.perf_counter()
            cached = redis_get(redis_client, tenant_id, messages)
            redis_ms = seconds_to_ms(time.perf_counter() - t0)
            if cached:
                ctx.cache_hit = True
                ctx.cache_source = "redis"
                ctx.cache_saved_usd = estimate_cache_save(
                    prompt,
                    baseline_model=get_costliest_available_model(get_verified_providers()),
                )
                ctx.record("redis_cache", "HIT", redis_ms)
                asyncio.create_task(_write_cache_hit_trace(ctx, trace_id))
                data["mock_response"] = json.loads(cached)
                data.setdefault("metadata", {})["_tapiod_req_id"] = trace_id
                data["tenant_id"] = tenant_id
                data["model"] = model
                return data
            ctx.record("redis_cache", "miss", redis_ms)

        # --- L2: Qdrant semantic cache ---
        if not bypass_cache:
            threshold = config.get("cache_similarity_threshold", 0.85)
            keyword_threshold = config.get("cache_keyword_overlap_threshold", 0.6)
            t0 = time.perf_counter()
            cached_text = qdrant_cache_get(
                qdrant, vec, tenant_id, prompt,
                threshold=threshold, keyword_threshold=keyword_threshold,
            )
            qdrant_ms = seconds_to_ms(time.perf_counter() - t0)
            if cached_text:
                ctx.cache_hit = True
                ctx.cache_source = "qdrant"
                ctx.cache_saved_usd = estimate_cache_save(
                    prompt,
                    baseline_model=get_costliest_available_model(get_verified_providers()),
                )
                ctx.record("qdrant_cache", "HIT", qdrant_ms)
                mock = {"choices": [{"message": {"role": "assistant", "content": cached_text}}],
                        "model": "cached", "usage": {"total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0}}
                if services_status["redis_ready"] and redis_client:
                    redis_set(redis_client, tenant_id, messages, json.dumps(mock))
                asyncio.create_task(_write_cache_hit_trace(ctx, trace_id))
                data["mock_response"] = mock
                data.setdefault("metadata", {})["_tapiod_req_id"] = trace_id
                data["tenant_id"] = tenant_id
                data["model"] = model
                return data
            ctx.record("qdrant_cache", "miss", qdrant_ms)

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

        # --- Headroom compression ---
        if raw_mode:
            ctx.record("headroom", "skipped (raw_mode)", 0.0)
        elif not features["headroom"]:
            ctx.record("headroom", "skipped (disabled)", 0.0)
        elif HEADROOM_AVAILABLE:
            t0 = time.perf_counter()
            try:
                hr_model = _HEADROOM_MODEL_MAP.get(chosen, "gpt-4o")
                hr_result = headroom_compress(messages, model=hr_model)
                messages = hr_result.messages
                hr_ms = seconds_to_ms(time.perf_counter() - t0)
                if hr_result.tokens_saved > 0:
                    ctx.record("headroom", f"{hr_result.tokens_saved} tokens saved ({hr_result.compression_ratio:.0%})", hr_ms)
                else:
                    ctx.record("headroom", "no compression needed", hr_ms)
            except Exception as e:
                hr_ms = seconds_to_ms(time.perf_counter() - t0)
                ctx.record("headroom", f"skipped ({type(e).__name__})", hr_ms)

        # --- Tool selection (skipped on follow-up requests to prevent re-triggering) ---
        t0 = time.perf_counter()
        bypass_tool_inject = (data.get("metadata", {}).get("bypass_tool_inject", False)
                               or raw_mode or not features["tool_injection"])
        if bypass_tool_inject:
            tools_to_inject = []
        else:
            try:
                tool_resp = qdrant.query_points(
                    collection_name="tool_registry",
                    query=vec,
                    limit=3,
                    score_threshold=0.58,
                )
                tools_to_inject = [json.loads(r.payload["tool_data"]) for r in tool_resp.points]
            except Exception:
                tools_to_inject = []
        tool_ms = seconds_to_ms(time.perf_counter() - t0)

        if tools_to_inject:
            ctx.injected_tools = tools_to_inject
            data["tools"] = tools_to_inject
            tool_names = [t["function"]["name"] for t in tools_to_inject]
            try:
                LAST_TOOLS_PATH.write_text(json.dumps({tenant_id: tool_names}))
            except Exception:
                pass
            ctx.record("tool_select", ", ".join(tool_names), tool_ms)
        elif bypass_tool_inject and prior_ctx and prior_ctx.injected_tools:
            ctx.injected_tools = prior_ctx.injected_tools
            tool_names = [t["function"]["name"] for t in prior_ctx.injected_tools]
            ctx.record("tool_select", f"already selected in prior turn: {', '.join(tool_names)}", tool_ms)
        else:
            ctx.record("tool_select", "none", tool_ms)

        _store_ctx(trace_id, ctx)
        data["messages"] = messages
        data["tenant_id"] = tenant_id
        data.setdefault("metadata", {})["_tapiod_req_id"] = trace_id
        return data

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        req_id = data.get("metadata", {}).get("_tapiod_req_id")
        ctx: Optional[RequestContext] = _ctx_store.get(req_id) if req_id else None
        if ctx is None:
            return response

        features = get_enabled_features(load_routing_config())

        if isinstance(response, dict):
            response_text = response.get("choices", [{}])[0].get("message", {}).get("content", "")
        else:
            response_text = (response.choices[0].message.content
                             if hasattr(response, "choices") else "")

        if ctx.cache_hit:
            if isinstance(response, dict):
                response.setdefault("usage", {})
                response["usage"].update({"total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0})
                response["model"] = "cached"
            if hasattr(response, "usage") and response.usage:
                response.usage.total_tokens = 0
                response.usage.prompt_tokens = 0
                response.usage.completion_tokens = 0

        ctx.compute_total_saved()

        trace_dict = ctx.to_trace_dict()
        if isinstance(response, dict):
            response["_tapiod_trace"] = trace_dict

        # Write trace to Redis side-channel for the agent endpoint (cross-process)
        trace_redis_id = (data.get("metadata") or {}).get("_tapiod_trace_id", "")
        if trace_redis_id and redis_client and services_status["redis_ready"]:
            try:
                redis_client.setex(f"tapiod:trace:{trace_redis_id}", 10, json.dumps(trace_dict))
            except Exception:
                pass

        async def _write_cache():
            if not ctx.cache_hit and response_text:
                qdrant_cache_set(qdrant, ctx.vec, ctx.tenant_id, ctx.prompt, response_text)
                if services_status["redis_ready"] and redis_client:
                    mock = {"choices": [{"message": {"role": "assistant", "content": response_text}}],
                            "model": "cached", "usage": {"total_tokens": 0}}
                    redis_set(redis_client, ctx.tenant_id, ctx.messages, json.dumps(mock))

        async def _write_memory():
            if not ctx.cache_hit and response_text:
                async def call_llm(messages, model="fast-groq"):
                    async with httpx.AsyncClient() as client:
                        r = await client.post(
                            f"{LITELLM_PROXY_URL}/v1/chat/completions",
                            json={"model": model, "messages": messages, "max_tokens": 100},
                            timeout=10.0,
                        )
                        return r.json()["choices"][0]["message"]["content"]
                await memory_extract_and_store(
                    qdrant, embedding_model, ctx.user_id, ctx.tenant_id,
                    ctx.prompt, response_text, call_llm,
                )

        asyncio.create_task(_write_cache())
        if features["memory"]:
            asyncio.create_task(_write_memory())

        # ── Write to DB from here (ctx is guaranteed non-None) ──────────────
        # async_log_success_event runs in LiteLLM internals and loses ctx
        # because the metadata injected by the pre_call hook doesn't survive
        # into that callback's kwargs. Post-call hook has data["metadata"] intact.
        usage = {}
        if isinstance(response, dict):
            usage = response.get("usage") or {}
        elif hasattr(response, "usage") and response.usage:
            usage = response.usage
        prompt_tokens = (getattr(usage, "prompt_tokens", None)
                         or (usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0))
        completion_tokens = (getattr(usage, "completion_tokens", None)
                             or (usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0))

        cache_hit    = ctx.cache_hit
        cache_source = ctx.cache_source or ""
        cache_saved  = ctx.cache_saved_usd or 0.0
        routing_saved = ctx.routing_saved_usd or 0.0
        total_saved  = ctx.total_saved_usd or 0.0
        mem_tokens   = ctx.memory_tokens_saved or 0
        provider_model = ctx.provider_model or "unknown"

        if cache_hit:
            prompt_tokens = 0
            completion_tokens = 0

        latency = time.perf_counter() - ctx.req_start

        async def _write_db():
            try:
                actual_cost = 0.0
                if not cache_hit and prompt_tokens + completion_tokens > 0:
                    try:
                        from litellm import cost_per_token as _cpt
                        from router import MODEL_MAP as _MODEL_MAP
                        m = _MODEL_MAP.get(provider_model, "groq/llama-3.1-8b-instant")
                        c_in, c_out = _cpt(model=m, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
                        actual_cost = (c_in or 0.0) + (c_out or 0.0)
                    except Exception:
                        pass

                conn = await asyncpg.connect(DB_DSN)
                await conn.execute(
                    '''INSERT INTO requests_log
                       (timestamp, tenant_id, user_id, latency, model, provider,
                        tokens, prompt_tokens, completion_tokens, cost, actual_cost_usd,
                        cache_hit, cache_source, cache_saved_usd, routing_saved_usd,
                        memory_tokens_saved, total_saved_usd, blocked, pipeline_trace)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)''',
                    datetime.now(), ctx.tenant_id, ctx.user_id,
                    latency, provider_model,
                    provider_model.split("-")[1] if "-" in provider_model else "groq",
                    prompt_tokens + completion_tokens, prompt_tokens, completion_tokens,
                    actual_cost, actual_cost,
                    cache_hit, cache_source, cache_saved, routing_saved,
                    mem_tokens, total_saved, False,
                    json.dumps(ctx.pipeline_trace),
                )
                await conn.close()
            except Exception as e:
                print(f"DB log error (post_call): {e}")

        asyncio.create_task(_write_db())
        return response

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        # DB write happens in async_post_call_success_hook where ctx is always available.
        # This handler only back-fills response_cost from LiteLLM's built-in pricing.
        meta = kwargs.get("metadata") or {}
        req_id = meta.get("_tapiod_trace_id") or meta.get("_tapiod_req_id")
        ctx: Optional[RequestContext] = _ctx_store.get(req_id) if req_id else None
        if ctx is not None:
            ctx.actual_cost_usd = kwargs.get("response_cost", 0.0) or 0.0

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        try:
            conn = await asyncpg.connect(DB_DSN)
            await conn.execute(
                '''INSERT INTO requests_log
                   (timestamp, tenant_id, user_id, latency, model, cost, actual_cost_usd, blocked)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8)''',
                datetime.now(), "unknown", "unknown", 0.0, "blocked", 0.0, 0.0, True,
            )
            await conn.close()
        except Exception:
            pass


proxy_hooks = GatewayHooks()
