# Compare Mode: Session-Level Savings Proof-of-Concept

**Date:** 2026-07-02
**Status:** Approved

## Context

TAPIOD's pitch is that it saves cost/tokens via caching, smart routing, and context compression without hurting answer quality. There's currently no way to *prove* this live — the dashboard shows aggregate historical savings, but there's no side-by-side demonstration that "here's what TAPIOD gave you, here's what you'd have gotten calling the raw model directly, and here's how much cheaper the session was."

Compare Mode adds a Playground toggle that runs two independently-coherent conversation threads in parallel for the whole session — one through the full TAPIOD pipeline, one as a raw passthrough with every optimization layer disabled — with a running cost/savings tally.

---

## Approach

Extend the existing bypass-flag pattern already in `backend/tapiod_agent/llm_service.py` (`bypass_cache`, `bypass_tool_inject`) with one new metadata flag, `raw_mode`. The frontend fires two parallel requests per turn to the same existing `/api/agent/chat/completions` endpoint — no new backend route.

Considered and rejected: a dedicated `/compare` endpoint that fires both calls server-side via `asyncio.gather`. Rejected because it duplicates request-building logic and adds a new response contract for no real benefit over two parallel client-side fetches.

---

## Backend: `raw_mode` flag

In `async_pre_call_hook` (`backend/tapiod_agent/llm_service.py`):

- Read `raw_mode = data.get("metadata", {}).get("raw_mode", False)`.
- When `raw_mode` is true:
  - Force `bypass_cache = True` (reuses existing Redis/Qdrant cache-skip logic).
  - Skip the RouteLLM/KNN classification block entirely — do **not** overwrite `data["model"]`. The raw thread calls exactly the model alias the user selected in the UI, unrouted.
  - Skip the headroom context-compression block — send the full, uncompressed message list.
  - Force `tools_to_inject = []` (reuses existing tool-skip logic; no tool injection).
- Each skipped layer still calls `ctx.record(...)` with a `"skipped (raw_mode)"` result so the response's `_tapiod_trace` stays populated with **real** `actual_cost_usd`/`provider_model`/latency — this is what makes the frontend's savings math genuine measurement, not the existing hypothetical `baseline_usd` estimate in `cost.py`.
- Memory recall (`memory_retrieve`) is **not** gated by `raw_mode` — it's a product feature, not a cost-saving optimization layer, and both threads should have equal access to per-tenant memory facts.

No new endpoint, no new DB columns.

---

## Frontend: Compare Mode UI (`frontend/src/app/playground/page.tsx`)

- New "Compare mode" toggle in the Playground header. Off by default — existing single-column behavior is unchanged when off.
- When on, layout splits into two columns that scroll together:
  - **TAPIOD** (left) — existing behavior, existing per-message trace/pipeline viewer.
  - **Raw — no optimization** (right) — same conversation, `raw_mode: true`. Shows a simple per-message badge (model, cost, latency) instead of the full pipeline viewer, since its pipeline is intentionally empty.
- Toggling Compare mode on **mid-conversation** seeds the raw thread's history by copying the existing `messages` array (plain `{role, content}` pairs, stripped of `attachments` and any TAPIOD-specific fields) — both threads are apples-to-apples in context from that point forward.
- Each send, while Compare mode is on, fires two parallel requests via `Promise.all` (not sequential) — the normal request and a `raw_mode: true` request — each appended to its own thread's message array. This keeps multi-turn context independently coherent per thread and keeps perceived latency to roughly one round-trip instead of two.
- A summary bar above the columns shows session-running totals: cumulative TAPIOD cost, cumulative raw cost, and `% saved` — computed by summing each turn's real `_tapiod_trace.actual_cost_usd` per thread as messages arrive.

---

## Data Model

Extend the existing `ChatSession` interface:

```ts
interface ChatSession {
  id: string;
  title: string;
  updatedAt: number;
  messages: Message[];          // existing: TAPIOD thread
  tenant_id?: string;
  user_id?: string;
  compareMode?: boolean;        // new
  rawMessages?: Message[];      // new: raw thread, only present when compareMode used
  compareTotals?: {             // new: running savings tally
    tapiodCostUsd: number;
    rawCostUsd: number;
  };
}
```

`chat_sessions.messages` in Postgres is already a JSONB column with no fixed schema — this is a shape change to what gets serialized in the existing `POST /api/chats` save call. **No DB migration required.**

`compareTotals` is derived/recomputed client-side by summing real per-turn trace costs; it is not tracked independently server-side.

---

## Testing / Verification

- **Backend unit test** (`backend/tests/unit/`, following the existing `bypass_cache` test style in `test_cache.py`): assert that when `raw_mode=true` is set on the request, `async_pre_call_hook` does not call `qdrant_cache_get`/`redis_get`, does not call `routellm_classify` or `headroom_compress`, leaves `data["model"]` equal to the originally requested model, and injects no tools.
- **Manual verification**: run the actual Playground with Compare mode on across a multi-turn conversation. Confirm both columns render independently coherent answers, confirm the summary bar's cumulative math matches the sum of each turn's real trace costs, and confirm session save/reload round-trips `compareMode`/`rawMessages`/`compareTotals` correctly.

---

## Out of Scope

- Editing/regenerating a single turn within Compare mode (existing regenerate button behavior on the TAPIOD side only, for now).
- A "diff" or scoring view that automatically judges whether the two answers are equivalent — this is a manual visual comparison for the PoC, not an automated quality gate. (The separately-tracked [LLM-judge cache gate] work is unrelated — that's for cache-hit correctness, not this feature.)
- Compare mode is not the default state and is not persisted as a global user preference — it's per-session, toggled per chat.
