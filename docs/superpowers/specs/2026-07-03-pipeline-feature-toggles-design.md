# Pipeline Feature Toggles

**Date:** 2026-07-03
**Status:** Approved

## Context

`backend/tapiod_agent/llm_service.py`'s `async_pre_call_hook` always runs every
pipeline stage (caching, RouteLLM classification, headroom compression, memory
recall, dynamic tool injection) unconditionally. There's no way for a user to
disable a stage they don't want, e.g. to isolate cost/latency contribution of
one stage, or because they simply prefer routing/caching off.

The Config page already has decorative "Coming Soon" panels (Guardrails, PII
Masking) built with a disabled-looking `COMING_SOON_TOGGLE` component, but no
real, functional toggles exist anywhere yet.

---

## Scope

**Five real, functional toggles** — one per currently-implemented pipeline
stage:

| Feature | OFF behavior |
|---|---|
| **Caching** | Full bypass: no L1 (Redis) or L2 (Qdrant) read, no write. Every request is fresh. Reuses the existing `bypass_cache` mechanism. |
| **Smart Routing** | Skip RouteLLM/KNN complexity classification entirely. Always route to the cheapest **fast**-tier model (never silently escalates to heavy while off). |
| **Headroom** | Skip context compression; send the full prompt as-is. |
| **Memory** | Skip both recall (no facts injected into the system prompt) and extraction (nothing new gets stored). |
| **Tool Injection** | Never query the tool registry or inject tools, even if the prompt semantically matches one. |

**Plus two new "Coming Soon" placeholder panels** (same decorative pattern as
the existing Guardrails/PII Masking panels — disabled, non-functional):

- **Prompt Injection Safety**: "Detect injected instructions in user input",
  "Detect jailbreak attempts", "Sanitize tool/RAG content before it reaches
  the model"

The existing Guardrails panel (Block harmful content / Max tokens per request
/ Rate limit per tenant) and PII Masking panel are already present and need no
changes.

---

## Storage

New `"features"` object in `backend/routing_config.json`, sibling to the
existing threshold keys — same "read fresh every request, no restart needed"
pattern already used for `cache_similarity_threshold` etc.:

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
  "tiers": { "...": "unchanged" }
}
```

`router.py`'s `load_routing_config()` fallback dict gets the same `"features"`
block (all `true`) so a fresh/corrupted config still behaves like today.

---

## Backend Changes

**`backend/tapiod_agent/llm_service.py`** — `async_pre_call_hook` reads
`config = load_routing_config()` once (already does, for thresholds) and adds
`features = config.get("features", {})`, then guards each stage at the exact
point it currently runs unconditionally:

- `bypass_cache = ... or not features.get("caching", True)` (existing line,
  one clause added)
- Routing: `if not features.get("routing", True): chosen = pick_provider(available, 0.0)` —
  reuses `pick_provider` with a fixed low complexity score so it deterministically
  picks fast tier, rather than duplicating tier-selection logic.
- Headroom: wrap the existing `elif HEADROOM_AVAILABLE:` condition with
  `features.get("headroom", True)`.
- Memory: guard the `memory_retrieve(...)` call (pre-call) the same way;
  guard `memory_extract_and_store(...)` in `async_post_call_success_hook`
  the same way (needs its own `load_routing_config()` read there, or the
  flag threaded through `ctx`/ trace metadata — see Implementation Notes).
- Tool injection: guard alongside the existing `bypass_tool_inject` check —
  `bypass_tool_inject = ... or not features.get("tool_injection", True)`.

**`backend/main.py`** — extend the existing `PATCH /api/config/thresholds`
endpoint to also accept a `features` dict and merge it into the persisted
config (shallow merge: only keys present in the request body are updated,
same as the existing threshold fields).

---

## Frontend Changes

**`frontend/src/app/config/page.tsx`**:

1. New `ToggleRow` component (real, interactive — checked state driven by
   `tiers?.features?.[key]`, `onChange` calls the same `updateThreshold`-style
   PATCH helper but for the `features.<key>` path).
2. New "Pipeline Features" panel, positioned between the existing
   "Thresholds" panel and the "Guardrails — Coming Soon" panel, with the five
   toggles above.
3. New "Prompt Injection Safety — Coming Soon" panel, styled identically to
   the existing Guardrails/PII Masking panels (same `opacity-70`,
   `COMING_SOON_TOGGLE`, "Coming Soon" badge), positioned after PII Masking.

---

## Implementation Notes

- The `memory` toggle needs to reach `async_post_call_success_hook` (for the
  extraction/write side), which doesn't currently call `load_routing_config()`.
  Simplest fix: read config there too (cheap, it's a local JSON file read,
  consistent with the existing pattern elsewhere in the hook).
- `pick_provider(available, 0.0)` for the routing-off path reliably resolves
  to the fast tier: the dashboard's `complexity_threshold` slider is bounded
  to `[0.1, 0.9]` (see `SliderRow` usage in `config/page.tsx`), so `0.0` is
  always below the threshold regardless of user configuration. A unit test
  should still pin this behavior explicitly rather than relying on the
  slider bound alone.

---

## Testing

- Unit tests in `backend/tests/unit/` (likely a new `test_feature_toggles.py`
  or additions to `test_router.py`/`test_cache.py`): each toggle OFF produces
  the documented bypass behavior; toggle ON (default) is unchanged from
  today's behavior.
- Live verification: flip each toggle via the dashboard, confirm via the
  `_tapiod_trace` pipeline (e.g. `caching: off` → `redis_cache`/`qdrant_cache`
  steps show `"skipped (disabled)"` rather than running).
- Frontend: `npm run build` + `npm run lint` clean; manual check in the
  dashboard that toggles persist across a page refresh (reading from
  `GET /api/config/tiers`, which already returns the full config dict).
