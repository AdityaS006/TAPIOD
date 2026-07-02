# Compare Mode Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Playground "Compare mode" that runs two parallel, independently-coherent conversation threads (TAPIOD-optimized vs. raw passthrough) for a whole session, with a running cost/savings tally, to prove cumulative session savings without quality loss.

**Architecture:** A new `raw_mode` metadata flag added to the existing bypass-flag pattern in `backend/tapiod_agent/llm_service.py`'s `async_pre_call_hook` short-circuits cache lookup, RouteLLM/headroom, and tool injection, while leaving the requested model and memory recall untouched. The Playground frontend fires two parallel requests per turn to the same existing `/api/agent/chat/completions` endpoint (one normal, one `raw_mode: true`), renders two columns, and persists both threads plus running totals in the existing `chat_sessions` JSONB-backed table via two new additive columns.

**Tech Stack:** FastAPI + LiteLLM proxy hook (Python), Next.js 16 App Router client component (TypeScript/React), Postgres (asyncpg), pytest + pytest-asyncio.

## Global Constraints

- No new backend endpoints — reuse `/api/agent/chat/completions` and `/api/chats`.
- No DB migration tooling — schema changes via `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, matching the existing precedent in `backend/main.py` (`ALTER TABLE requests_log ADD COLUMN IF NOT EXISTS tokens INT DEFAULT 0;`).
- Compare mode is off by default and per-session (not a global preference).
- Raw thread does not get cache, routing, headroom compression, or tool injection. Raw thread **does** get memory recall (not a cost-saving optimization layer, per approved spec).
- Follow existing code patterns exactly: `bypass_cache`/`bypass_tool_inject` style for the new backend flag; single-file page component style for the frontend (no new files for Playground).

---

### Task 1: Backend — `raw_mode` flag in the pre-call hook

**Files:**
- Modify: `backend/tapiod_agent/llm_service.py:100-340` (`async_pre_call_hook`)
- Test: `backend/tests/unit/test_llm_service.py` (new file)

**Interfaces:**
- Consumes: existing `GatewayHooks.async_pre_call_hook(user_api_key_dict, cache, data, call_type)` signature — unchanged.
- Produces: when `data["metadata"]["raw_mode"] is True`, the returned `data` dict has `data["model"]` unchanged from the request, no `data["tools"]` key, and the pre-call hook does not invoke `qdrant_cache_get`, `redis_get`, `routellm_classify`, or `headroom_compress`. Later tasks (frontend) rely on this contract: sending `metadata: {"raw_mode": true}` gets a genuinely unoptimized passthrough call.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/unit/test_llm_service.py`:

```python
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && source venv/bin/activate && python -m pytest tests/unit/test_llm_service.py -v`
Expected: `test_raw_mode_skips_cache_routing_headroom_and_tools` FAILS (routing/headroom/tools still run because `raw_mode` isn't read yet — `mock_routellm_classify.assert_not_called()` fails). `test_normal_mode_still_calls_routing` should already PASS (documents current behavior).

- [ ] **Step 3: Implement `raw_mode` handling**

In `backend/tapiod_agent/llm_service.py`, extract the flag right after `model` is read (currently line 110):

```python
        model = data.get("model", "heavy-groq")
```
becomes:
```python
        model = data.get("model", "heavy-groq")
        raw_mode = data.get("metadata", {}).get("raw_mode", False)
```

Force cache bypass (currently line 154):
```python
        bypass_cache = data.get("metadata", {}).get("bypass_cache", False)
```
becomes:
```python
        bypass_cache = data.get("metadata", {}).get("bypass_cache", False) or raw_mode
```

Replace the routing block (currently lines 275-288):
```python
        # --- RouteLLM MF routing (falls back to KNN if RouteLLM unavailable) ---
        t0 = time.perf_counter()
        complexity, router_name = routellm_classify(prompt, qdrant=qdrant, vec=vec)
        available = get_available_providers()
        chosen = pick_provider(available, complexity)
        route_ms = seconds_to_ms(time.perf_counter() - t0)
        ctx.complexity_score = complexity
        ctx.provider_model = chosen
        ctx.routing_saved_usd = compute_routing_save(
            chosen, available,
            int(len(prompt.split()) * 1.3), 150
        )
        ctx.record(router_name, f"{chosen} (score {complexity:.2f})", route_ms)
        data["model"] = chosen
```
with:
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
                chosen, available,
                int(len(prompt.split()) * 1.3), 150
            )
            ctx.record(router_name, f"{chosen} (score {complexity:.2f})", route_ms)
        data["model"] = chosen
```

Replace the headroom block (currently lines 290-304):
```python
        # --- Headroom compression ---
        if HEADROOM_AVAILABLE:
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
```
with:
```python
        # --- Headroom compression ---
        if raw_mode:
            ctx.record("headroom", "skipped (raw_mode)", 0.0)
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
```

Force tool bypass (currently line 308):
```python
        bypass_tool_inject = data.get("metadata", {}).get("bypass_tool_inject", False)
```
becomes:
```python
        bypass_tool_inject = data.get("metadata", {}).get("bypass_tool_inject", False) or raw_mode
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && source venv/bin/activate && python -m pytest tests/unit/test_llm_service.py -v`
Expected: both tests PASS.

- [ ] **Step 5: Run the full backend suite to check for regressions**

Run: `cd backend && source venv/bin/activate && python -m pytest tests/unit -q`
Expected: all tests pass (40 existing + 2 new = 42).

- [ ] **Step 6: Commit**

```bash
git add backend/tapiod_agent/llm_service.py backend/tests/unit/test_llm_service.py
git commit -m "feat: add raw_mode bypass flag for Compare Mode baseline calls"
```

---

### Task 2: Backend — persist Compare Mode fields on chat sessions

**Files:**
- Modify: `backend/main.py:229-236` (DDL), `backend/main.py:422-462` (`get_chats`, `save_chat`)

**Interfaces:**
- Consumes: none from Task 1.
- Produces: `GET /api/chats` now returns `compareMode: bool`, `rawMessages: list`, `compareTotals: {tapiodCostUsd: float, rawCostUsd: float}` per session (defaulted when absent on old rows). `POST /api/chats` now accepts and persists those same optional fields. Task 3 (frontend) relies on these exact field names round-tripping.

- [ ] **Step 1: Add the new columns to the DDL**

In `backend/main.py`, the `chat_sessions` table creation (currently lines 229-236):
```python
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id VARCHAR(255) PRIMARY KEY,
                tenant_id VARCHAR(255) NOT NULL,
                user_id VARCHAR(255) NOT NULL,
                title VARCHAR(255) NOT NULL,
                updated_at TIMESTAMP NOT NULL,
                messages JSONB NOT NULL
            );
```
becomes:
```python
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id VARCHAR(255) PRIMARY KEY,
                tenant_id VARCHAR(255) NOT NULL,
                user_id VARCHAR(255) NOT NULL,
                title VARCHAR(255) NOT NULL,
                updated_at TIMESTAMP NOT NULL,
                messages JSONB NOT NULL
            );
            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS compare_mode BOOLEAN DEFAULT FALSE;
            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS raw_messages JSONB DEFAULT '[]';
            ALTER TABLE chat_sessions ADD COLUMN IF NOT EXISTS compare_totals JSONB DEFAULT '{"tapiodCostUsd":0,"rawCostUsd":0}';
```

- [ ] **Step 2: Update `get_chats` to return the new fields**

Currently (lines 422-444):
```python
@app.get("/api/chats")
async def get_chats(user_id: str, tenant_id: str):
    try:
        conn = await asyncpg.connect(DB_DSN)
        rows = await conn.fetch('''
            SELECT id, title, updated_at, messages
            FROM chat_sessions
            WHERE user_id = $1 AND tenant_id = $2
            ORDER BY updated_at DESC
        ''', user_id, tenant_id)
        await conn.close()

        sessions = []
        for r in rows:
            sessions.append({
                "id": r["id"],
                "title": r["title"],
                "updatedAt": r["updated_at"].timestamp() * 1000,
                "messages": json.loads(r["messages"])
            })
        return sessions
    except Exception as e:
        return {"error": str(e)}
```
becomes:
```python
@app.get("/api/chats")
async def get_chats(user_id: str, tenant_id: str):
    try:
        conn = await asyncpg.connect(DB_DSN)
        rows = await conn.fetch('''
            SELECT id, title, updated_at, messages, compare_mode, raw_messages, compare_totals
            FROM chat_sessions
            WHERE user_id = $1 AND tenant_id = $2
            ORDER BY updated_at DESC
        ''', user_id, tenant_id)
        await conn.close()

        sessions = []
        for r in rows:
            sessions.append({
                "id": r["id"],
                "title": r["title"],
                "updatedAt": r["updated_at"].timestamp() * 1000,
                "messages": json.loads(r["messages"]),
                "compareMode": r["compare_mode"] or False,
                "rawMessages": json.loads(r["raw_messages"]) if r["raw_messages"] else [],
                "compareTotals": json.loads(r["compare_totals"]) if r["compare_totals"] else {"tapiodCostUsd": 0, "rawCostUsd": 0},
            })
        return sessions
    except Exception as e:
        return {"error": str(e)}
```

- [ ] **Step 3: Update `save_chat` to accept and persist the new fields**

Currently (lines 446-462):
```python
@app.post("/api/chats")
async def save_chat(session: dict):
    try:
        conn = await asyncpg.connect(DB_DSN)
        await conn.execute('''
            INSERT INTO chat_sessions (id, tenant_id, user_id, title, updated_at, messages)
            VALUES ($1, $2, $3, $4, to_timestamp($5), $6)
            ON CONFLICT (id) DO UPDATE SET
                title = EXCLUDED.title,
                updated_at = EXCLUDED.updated_at,
                messages = EXCLUDED.messages
        ''', session["id"], session["tenant_id"], session["user_id"], session["title"],
             session["updatedAt"] / 1000.0, json.dumps(session["messages"]))
        await conn.close()
        return {"status": "success"}
    except Exception as e:
        return {"error": str(e)}
```
becomes:
```python
@app.post("/api/chats")
async def save_chat(session: dict):
    try:
        conn = await asyncpg.connect(DB_DSN)
        await conn.execute('''
            INSERT INTO chat_sessions (id, tenant_id, user_id, title, updated_at, messages, compare_mode, raw_messages, compare_totals)
            VALUES ($1, $2, $3, $4, to_timestamp($5), $6, $7, $8, $9)
            ON CONFLICT (id) DO UPDATE SET
                title = EXCLUDED.title,
                updated_at = EXCLUDED.updated_at,
                messages = EXCLUDED.messages,
                compare_mode = EXCLUDED.compare_mode,
                raw_messages = EXCLUDED.raw_messages,
                compare_totals = EXCLUDED.compare_totals
        ''', session["id"], session["tenant_id"], session["user_id"], session["title"],
             session["updatedAt"] / 1000.0, json.dumps(session["messages"]),
             session.get("compareMode", False), json.dumps(session.get("rawMessages", [])),
             json.dumps(session.get("compareTotals", {"tapiodCostUsd": 0, "rawCostUsd": 0})))
        await conn.close()
        return {"status": "success"}
    except Exception as e:
        return {"error": str(e)}
```

- [ ] **Step 4: Restart the FastAPI server so the new DDL runs**

Run: `cd backend && source venv/bin/activate && pkill -f "uvicorn main:app" || true`
Then: `cd backend && source venv/bin/activate && nohup uvicorn main:app --port 4001 --host 0.0.0.0 > /tmp/fastapi.log 2>&1 &`
Wait ~2s, then verify it's up: `curl -s http://localhost:4001/api/config -o /dev/null -w "%{http_code}\n"`
Expected: `200`

- [ ] **Step 5: Manually verify the round-trip**

Run:
```bash
curl -s -X POST http://localhost:4001/api/chats \
  -H "Content-Type: application/json" \
  -d '{
    "id": "test_compare_session",
    "tenant_id": "default_tenant",
    "user_id": "demo_user",
    "title": "Compare mode test",
    "updatedAt": '"$(date +%s000)"',
    "messages": [{"role": "user", "content": "hi"}],
    "compareMode": true,
    "rawMessages": [{"role": "user", "content": "hi"}],
    "compareTotals": {"tapiodCostUsd": 0.0001, "rawCostUsd": 0.0005}
  }'
```
Expected: `{"status":"success"}`

Then:
```bash
curl -s "http://localhost:4001/api/chats?user_id=demo_user&tenant_id=default_tenant" | python3 -c "
import json,sys
sessions = json.load(sys.stdin)
s = next(s for s in sessions if s['id'] == 'test_compare_session')
assert s['compareMode'] is True
assert s['rawMessages'] == [{'role': 'user', 'content': 'hi'}]
assert s['compareTotals'] == {'tapiodCostUsd': 0.0001, 'rawCostUsd': 0.0005}
print('round-trip OK')
"
```
Expected: `round-trip OK`

Clean up the test row:
```bash
curl -s -X DELETE "http://localhost:4001/api/chats/test_compare_session?user_id=demo_user&tenant_id=default_tenant"
```

- [ ] **Step 6: Commit**

```bash
git add backend/main.py
git commit -m "feat: persist Compare Mode fields on chat_sessions"
```

---

### Task 3: Frontend — data model, toggle, dual parallel send, persistence

**Files:**
- Modify: `frontend/src/app/playground/page.tsx`

**Interfaces:**
- Consumes: `raw_mode` metadata flag (Task 1), `compareMode`/`rawMessages`/`compareTotals` fields on `GET`/`POST /api/chats` (Task 2).
- Produces: `compareMode: boolean`, `rawMessages: Message[]`, `compareTotals: {tapiodCostUsd: number; rawCostUsd: number}` state, and a `toggleCompareMode()` function. Task 4 (UI) renders these.

- [ ] **Step 1: Extend the `Message` and `ChatSession` interfaces**

Currently (lines 40-53):
```ts
interface Message {
  role: "user" | "assistant";
  content: string | MessageContentPart[];
  attachments?: Array<{ name: string; mimeType: string }>;
}

interface ChatSession {
  id: string;
  title: string;
  updatedAt: number;
  messages: Message[];
  tenant_id?: string;
  user_id?: string;
}
```
becomes:
```ts
interface Message {
  role: "user" | "assistant";
  content: string | MessageContentPart[];
  attachments?: Array<{ name: string; mimeType: string }>;
  rawStats?: { costUsd: number; latencyMs: number; providerModel: string };
}

interface CompareTotals {
  tapiodCostUsd: number;
  rawCostUsd: number;
}

interface ChatSession {
  id: string;
  title: string;
  updatedAt: number;
  messages: Message[];
  tenant_id?: string;
  user_id?: string;
  compareMode?: boolean;
  rawMessages?: Message[];
  compareTotals?: CompareTotals;
}
```

- [ ] **Step 2: Add Compare Mode state**

Currently (lines 101-113):
```ts
export default function Playground() {
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string>(() => `session_${Date.now()}`);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [trace, setTrace] = useState<TapiodTrace | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const [attachedFiles, setAttachedFiles] = useState<AttachedFile[]>([]);
  const [oneOffModel, setOneOffModel] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const baseModel = "heavy-groq";
```
becomes:
```ts
export default function Playground() {
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string>(() => `session_${Date.now()}`);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [trace, setTrace] = useState<TapiodTrace | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const [attachedFiles, setAttachedFiles] = useState<AttachedFile[]>([]);
  const [oneOffModel, setOneOffModel] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const baseModel = "heavy-groq";
  const [compareMode, setCompareMode] = useState(false);
  const [rawMessages, setRawMessages] = useState<Message[]>([]);
  const [compareTotals, setCompareTotals] = useState<CompareTotals>({ tapiodCostUsd: 0, rawCostUsd: 0 });

  const toggleCompareMode = () => {
    setCompareMode(prev => {
      const next = !prev;
      if (next && rawMessages.length === 0 && messages.length > 0) {
        setRawMessages(messages.map(m => ({ role: m.role, content: m.content })));
      }
      return next;
    });
  };
```

- [ ] **Step 3: Extend `saveSession` to persist Compare Mode fields**

Currently (lines 132-152):
```ts
  const saveSession = useCallback(async (id: string, msgs: Message[]) => {
    if (msgs.length === 0) return;
    const rawContent = msgs.find(m => m.role === "user")?.content ?? "Untitled";
    const firstUser = typeof rawContent === "string" ? rawContent : getDisplayText(rawContent);
    const title = firstUser.slice(0, 45) + (firstUser.length > 45 ? "…" : "");
    try {
      await fetch("/api/chats", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id,
          title,
          updatedAt: Date.now(),
          messages: msgs,
          tenant_id: TENANT_ID,
          user_id: USER_ID,
        }),
      });
      fetchSessions();
    } catch {}
  }, [fetchSessions]);
```
becomes:
```ts
  const saveSession = useCallback(async (
    id: string,
    msgs: Message[],
    rawMsgs: Message[] = [],
    totals: CompareTotals = { tapiodCostUsd: 0, rawCostUsd: 0 },
    compare: boolean = false,
  ) => {
    if (msgs.length === 0) return;
    const firstUserContent = msgs.find(m => m.role === "user")?.content ?? "Untitled";
    const firstUser = typeof firstUserContent === "string" ? firstUserContent : getDisplayText(firstUserContent);
    const title = firstUser.slice(0, 45) + (firstUser.length > 45 ? "…" : "");
    try {
      await fetch("/api/chats", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id,
          title,
          updatedAt: Date.now(),
          messages: msgs,
          tenant_id: TENANT_ID,
          user_id: USER_ID,
          compareMode: compare,
          rawMessages: rawMsgs,
          compareTotals: totals,
        }),
      });
      fetchSessions();
    } catch {}
  }, [fetchSessions]);
```

(Note: the pre-existing local variable `rawContent` — unrelated to the new "raw thread" concept — is renamed to `firstUserContent` here only because a second parameter named `rawMsgs` is being introduced nearby and the original name invited confusion. No behavior change.)

- [ ] **Step 4: Restore/reset Compare Mode state in `loadSession` and `newChat`**

Currently (lines 154-166):
```ts
  const loadSession = (session: ChatSession) => {
    setCurrentSessionId(session.id);
    setMessages(session.messages);
    setTrace(null);
    inputRef.current?.focus();
  };

  const newChat = () => {
    setCurrentSessionId(`session_${Date.now()}`);
    setMessages([]);
    setTrace(null);
    inputRef.current?.focus();
  };
```
becomes:
```ts
  const loadSession = (session: ChatSession) => {
    setCurrentSessionId(session.id);
    setMessages(session.messages);
    setTrace(null);
    setCompareMode(session.compareMode ?? false);
    setRawMessages(session.rawMessages ?? []);
    setCompareTotals(session.compareTotals ?? { tapiodCostUsd: 0, rawCostUsd: 0 });
    inputRef.current?.focus();
  };

  const newChat = () => {
    setCurrentSessionId(`session_${Date.now()}`);
    setMessages([]);
    setTrace(null);
    setCompareMode(false);
    setRawMessages([]);
    setCompareTotals({ tapiodCostUsd: 0, rawCostUsd: 0 });
    inputRef.current?.focus();
  };
```

- [ ] **Step 5: Fire two parallel requests in `sendMessage`**

Currently (lines 215-266):
```ts
  const sendMessage = async () => {
    if (!input.trim() || loading) return;
    const readyFiles = attachedFiles.filter(f => f.status === "ready");
    const assembled = buildContent(input, attachedFiles);
    const userMsg: Message = {
      role: "user",
      content: input,
      attachments: readyFiles.map(f => ({ name: f.name, mimeType: f.mimeType })),
    };
    const newMessages = [...messages, userMsg];
    setMessages(newMessages);
    setInput("");
    setAttachedFiles([]);
    setLoading(true);
    setTrace(null);

    const modelToUse = oneOffModel ?? baseModel;
    setOneOffModel(null);

    // Build API payload: all prior messages use stored content, last message uses assembled
    const apiMessages = newMessages.map((m, idx) =>
      idx === newMessages.length - 1
        ? { role: m.role, content: assembled }
        : { role: m.role, content: m.content }
    );

    try {
      const res = await fetch("/api/agent/chat/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: modelToUse,
          messages: apiMessages,
          user: USER_ID,
          metadata: {
            session_id: currentSessionId,
            ...(readyFiles.length > 0 ? { bypass_tool_inject: true } : {}),
          },
        }),
      });
      const data = await res.json();
      const content = data?.choices?.[0]?.message?.content ?? "No response.";
      const allMessages: Message[] = [...newMessages, { role: "assistant", content }];
      setMessages(allMessages);
      if (data._tapiod_trace) setTrace(data._tapiod_trace);
      await saveSession(currentSessionId, allMessages);
    } catch {
      setMessages(prev => [...prev, { role: "assistant", content: "Error reaching gateway." }]);
    } finally {
      setLoading(false);
    }
  };
```
becomes:
```ts
  const sendMessage = async () => {
    if (!input.trim() || loading) return;
    const readyFiles = attachedFiles.filter(f => f.status === "ready");
    const assembled = buildContent(input, attachedFiles);
    const userMsg: Message = {
      role: "user",
      content: input,
      attachments: readyFiles.map(f => ({ name: f.name, mimeType: f.mimeType })),
    };
    const newMessages = [...messages, userMsg];
    setMessages(newMessages);

    const newRawMessages = compareMode ? [...rawMessages, { role: "user", content: input } as Message] : rawMessages;
    if (compareMode) setRawMessages(newRawMessages);

    setInput("");
    setAttachedFiles([]);
    setLoading(true);
    setTrace(null);

    const modelToUse = oneOffModel ?? baseModel;
    setOneOffModel(null);

    // Build API payload: all prior messages use stored content, last message uses assembled
    const apiMessages = newMessages.map((m, idx) =>
      idx === newMessages.length - 1
        ? { role: m.role, content: assembled }
        : { role: m.role, content: m.content }
    );

    const tapiodCall = fetch("/api/agent/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: modelToUse,
        messages: apiMessages,
        user: USER_ID,
        metadata: {
          session_id: currentSessionId,
          ...(readyFiles.length > 0 ? { bypass_tool_inject: true } : {}),
        },
      }),
    }).then(res => res.json());

    const rawCall = compareMode
      ? fetch("/api/agent/chat/completions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model: modelToUse,
            messages: newRawMessages.map(m => ({ role: m.role, content: m.content })),
            user: USER_ID,
            metadata: { session_id: `${currentSessionId}_raw`, raw_mode: true },
          }),
        }).then(res => res.json())
      : Promise.resolve(null);

    try {
      const t0 = performance.now();
      const [data, rawData] = await Promise.all([tapiodCall, rawCall]);
      const latencyMs = performance.now() - t0;

      const content = data?.choices?.[0]?.message?.content ?? "No response.";
      const allMessages: Message[] = [...newMessages, { role: "assistant", content }];
      setMessages(allMessages);
      if (data._tapiod_trace) setTrace(data._tapiod_trace);

      const tapiodCostUsd = data._tapiod_trace?.actual_cost_usd ?? 0;

      if (compareMode && rawData) {
        const rawContent = rawData?.choices?.[0]?.message?.content ?? "No response.";
        const rawCostUsd = rawData._tapiod_trace?.actual_cost_usd ?? 0;
        const rawStats = {
          costUsd: rawCostUsd,
          latencyMs,
          providerModel: rawData._tapiod_trace?.provider_model ?? modelToUse,
        };
        const allRawMessages: Message[] = [...newRawMessages, { role: "assistant", content: rawContent, rawStats }];
        const newTotals: CompareTotals = {
          tapiodCostUsd: compareTotals.tapiodCostUsd + tapiodCostUsd,
          rawCostUsd: compareTotals.rawCostUsd + rawCostUsd,
        };
        setRawMessages(allRawMessages);
        setCompareTotals(newTotals);
        await saveSession(currentSessionId, allMessages, allRawMessages, newTotals, true);
      } else {
        await saveSession(currentSessionId, allMessages, rawMessages, compareTotals, compareMode);
      }
    } catch {
      setMessages(prev => [...prev, { role: "assistant", content: "Error reaching gateway." }]);
    } finally {
      setLoading(false);
    }
  };
```

- [ ] **Step 6: Add a minimal toggle button so the feature is end-to-end testable**

Currently (line 452):
```tsx
        <h1 className="text-xl font-bold mb-4">Playground</h1>
```
becomes:
```tsx
        <div className="flex items-center justify-between mb-4">
          <h1 className="text-xl font-bold">Playground</h1>
          <button
            onClick={toggleCompareMode}
            className={`text-xs px-3 py-1.5 rounded-lg border transition-colors ${
              compareMode
                ? "bg-[var(--accent-purple)]/20 border-[var(--accent-purple)]/40 text-[var(--accent-purple-light)]"
                : "border-white/10 text-[var(--text-muted)] hover:border-white/20"
            }`}
          >
            {compareMode ? "⚖ Compare mode: ON" : "⚖ Compare mode: OFF"}
          </button>
        </div>
```

- [ ] **Step 7: Manually verify**

Run: `cd frontend && npm run dev` (leave running), and in another terminal confirm the page compiles:
```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:3000/playground
```
Expected: `200`

In the browser at `http://localhost:3000/playground`:
1. Click "Compare mode: OFF" — it should switch to "Compare mode: ON".
2. Send a message ("What is 2+2?"). Open browser DevTools → Network tab. Confirm **two** POST requests to `/api/agent/chat/completions` fired — one without `raw_mode` in its body, one with `"raw_mode":true`.
3. Reload the page. Confirm the sidebar still shows the session (title derived from the first message) and Compare mode toggle state persisted correctly after re-selecting that chat from the sidebar (since Task 4's rendering isn't built yet, the raw thread won't be visually distinguishable yet — verify via Network tab / `curl "http://localhost:4001/api/chats?user_id=demo_user&tenant_id=default_tenant"` that the saved row has non-empty `rawMessages` and `compareTotals` with nonzero costs).

- [ ] **Step 8: Commit**

```bash
git add frontend/src/app/playground/page.tsx
git commit -m "feat: add Compare Mode state, toggle, and parallel raw_mode requests"
```

---

### Task 4: Frontend — dual-column rendering and summary bar

**Files:**
- Modify: `frontend/src/app/playground/page.tsx`

**Interfaces:**
- Consumes: `compareMode`, `rawMessages`, `compareTotals` state and `toggleCompareMode` from Task 3.
- Produces: visual two-column layout; no new exports (this is the leaf UI task).

- [ ] **Step 1: Extract a reusable message-list renderer**

Immediately before the `return (` statement (currently line 406), add:
```tsx
  const renderMessages = (msgs: Message[], showRegenerate: boolean) => (
    <>
      {msgs.length === 0 && (
        <p className="text-[var(--text-muted)] text-sm">
          {showRegenerate
            ? "Send a message. Watch the pipeline panel light up on the right."
            : "Raw responses will appear here once you send a message."}
        </p>
      )}
      {msgs.map((m, i) => (
        <div key={i} className={`flex flex-col gap-1 self-start max-w-[90%] ${m.role === "user" ? "self-end max-w-[80%]" : ""}`}>
          <div className={`rounded-lg p-3 text-sm ${
            m.role === "user"
              ? "bg-[var(--accent-purple)]/10 border border-[var(--accent-purple)]/20"
              : "bg-white/5 border border-white/5"
          }`}>
            <p className="text-[10px] uppercase tracking-wider text-[var(--text-muted)] mb-1">
              {m.role === "user" ? "You" : showRegenerate ? "TAPIOD" : "Raw"}
            </p>
            <p className="text-[var(--text-primary)] whitespace-pre-wrap">{getDisplayText(m.content)}</p>
            {m.attachments && m.attachments.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-2">
                {m.attachments.map((a, ai) => (
                  <span key={ai} className="flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] bg-white/5 border border-white/10 text-[var(--text-muted)]">
                    {fileIcon(a.mimeType, a.name)} {a.name}
                  </span>
                ))}
              </div>
            )}
            {m.rawStats && (
              <div className="flex items-center gap-2 mt-2 text-[10px] text-[var(--text-muted)]">
                <span className="text-[var(--accent-blue-light)]">{m.rawStats.providerModel}</span>
                <span>${m.rawStats.costUsd.toFixed(6)}</span>
                <span>{m.rawStats.latencyMs.toFixed(0)}ms</span>
              </div>
            )}
          </div>
          {m.role === "assistant" && showRegenerate && (
            <button
              onClick={() => regenerate(i)}
              disabled={loading}
              className="self-start flex items-center gap-1 text-[10px] text-[var(--text-muted)] hover:text-[var(--accent-purple-light)] disabled:opacity-30 transition-colors px-1"
            >
              ↻ Regenerate
            </button>
          )}
        </div>
      ))}
      {loading && (
        <div className="self-start bg-white/5 border border-white/5 rounded-lg p-3 text-sm text-[var(--text-muted)] animate-pulse">
          Processing through pipeline…
        </div>
      )}
    </>
  );
```

- [ ] **Step 2: Replace the message-list block with the single/dual-column switch**

Currently (lines 453-497), the block starting with:
```tsx
        <div className="flex-1 overflow-y-auto flex flex-col gap-3 mb-4">
          {messages.length === 0 && (
            <p className="text-[var(--text-muted)] text-sm">
              Send a message. Watch the pipeline panel light up on the right.
            </p>
          )}
          {messages.map((m, i) => (
```
... through the closing:
```tsx
          <div ref={bottomRef} />
        </div>
```
(this whole block, including the `loading` indicator inside it) is replaced with:
```tsx
        {compareMode ? (
          <>
            <div className="flex justify-between items-center mb-3 px-3 py-2 rounded-lg bg-white/5 border border-white/10 text-xs">
              <span className="text-[var(--text-muted)]">
                TAPIOD: <span className="text-[var(--accent-green)] font-semibold">${compareTotals.tapiodCostUsd.toFixed(6)}</span>
                {"  ·  "}Raw: <span className="text-[var(--accent-red)] font-semibold">${compareTotals.rawCostUsd.toFixed(6)}</span>
              </span>
              <span className="text-[var(--accent-purple-light)] font-semibold">
                {compareTotals.rawCostUsd > 0
                  ? `${(((compareTotals.rawCostUsd - compareTotals.tapiodCostUsd) / compareTotals.rawCostUsd) * 100).toFixed(1)}% saved`
                  : "No data yet"}
              </span>
            </div>
            <div className="flex-1 flex gap-3 overflow-hidden mb-4">
              <div className="flex-1 overflow-y-auto flex flex-col gap-3 pr-2 border-r border-white/5">
                <p className="text-[10px] uppercase tracking-widest text-[var(--accent-purple-light)]">TAPIOD (optimized)</p>
                {renderMessages(messages, true)}
                <div ref={bottomRef} />
              </div>
              <div className="flex-1 overflow-y-auto flex flex-col gap-3 pl-2">
                <p className="text-[10px] uppercase tracking-widest text-[var(--text-muted)]">Raw (no optimization)</p>
                {renderMessages(rawMessages, false)}
              </div>
            </div>
          </>
        ) : (
          <div className="flex-1 overflow-y-auto flex flex-col gap-3 mb-4">
            {renderMessages(messages, true)}
            <div ref={bottomRef} />
          </div>
        )}
```

- [ ] **Step 3: Type-check**

Run: `cd frontend && node node_modules/typescript/bin/tsc --noEmit -p tsconfig.json`
Expected: no output (no type errors).

- [ ] **Step 4: Manually verify in the browser**

With `npm run dev` running (from Task 3, restart if needed), open `http://localhost:3000/playground`:
1. With Compare mode off, confirm the chat still looks and behaves exactly as before (single column, Regenerate button on assistant messages).
2. Turn Compare mode on. Send "What is 2+2?" — confirm two columns appear side by side: left "TAPIOD (optimized)", right "Raw (no optimization)", both showing the user message and an assistant response.
3. Confirm the summary bar above the columns shows nonzero `TAPIOD: $...` and `Raw: $...` values and a `% saved` figure after the response lands.
4. Send a second message in the same session. Confirm both columns append correctly (multi-turn context intact — the second raw-thread reply should reference only prior raw-thread turns, not TAPIOD-thread cache/tool behavior).
5. Confirm the raw column's assistant bubble shows a small badge line with model name, cost, and latency.
6. Reload the page and reselect the same chat from the sidebar — confirm both columns and the summary totals restore correctly.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/playground/page.tsx
git commit -m "feat: add Compare Mode dual-column UI and session savings summary bar"
```
