import json
import os
import threading
from pathlib import Path

PROVIDER_COST_RANK = {
    "fast-groq":       0.06,
    "fast-gemini":     0.15,
    "fast-openai":     0.60,
    "fast-anthropic":  1.25,   # Haiku: $0.25/MTok in, $1.25/MTok out
    "heavy-groq":      0.89,
    "heavy-gemini":    1.25,
    "heavy-openai":    10.00,
    "heavy-anthropic": 75.00,  # Opus 4.8: $15/MTok in, $75/MTok out
}

MODEL_MAP = {
    "fast-groq":       "groq/llama-3.1-8b-instant",
    "fast-gemini":     "gemini/gemini-3.5-flash",
    "fast-openai":     "openai/gpt-4o-mini",
    "fast-anthropic":  "anthropic/claude-sonnet-4-6",
    "heavy-groq":      "groq/llama-3.3-70b-versatile",
    "heavy-gemini":    "gemini/gemini-3.1-pro-preview",
    "heavy-openai":    "openai/gpt-4o",
    "heavy-anthropic": "anthropic/claude-opus-4-8",
}

_CONFIG_PATH = Path(__file__).parent / "routing_config.json"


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


def save_routing_config(config: dict):
    with open(_CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)


# ── RouteLLM MF router (lazy-initialised, thread-safe) ────────────────────────
_rl_lock       = threading.Lock()
_rl_controller = None
_rl_broken     = False

# Threshold calibrated by LMSys on Chatbot-Arena data.
# 0.11875 → routes ~28 % of queries to the weak model while preserving ~95 % quality.
# Raise toward 0.5 to send more queries to the cheap model.
MF_THRESHOLD = 0.11875


def _get_routellm():
    global _rl_controller, _rl_broken
    if _rl_broken:
        return None
    if _rl_controller is not None:
        return _rl_controller
    with _rl_lock:
        if _rl_controller is not None:
            return _rl_controller
        try:
            os.environ.setdefault("OPENAI_API_KEY", "placeholder")
            from routellm.controller import Controller
            _rl_controller = Controller(
                routers=["mf"],
                strong_model="gpt-4o",
                weak_model="gpt-4o-mini",
                progress_bar=False,
            )
            print("[Router] RouteLLM MF controller ready", flush=True)
            return _rl_controller
        except Exception as e:
            print(f"[Router] RouteLLM init failed ({e}), falling back to KNN", flush=True)
            _rl_broken = True
            return None


def routellm_classify(prompt: str, qdrant=None, vec: list | None = None) -> tuple[float, str]:
    """
    Primary: RouteLLM MF matrix-factorisation router (trained on Chatbot Arena).
    Fallback: KNN vote against routing_examples collection in Qdrant.
    Returns (complexity_score, router_name) so callers can label traces correctly.
    """
    controller = _get_routellm()
    if controller is not None:
        try:
            result = controller.route(prompt, "mf", threshold=MF_THRESHOLD)
            score = 1.0 if result == "gpt-4o" else 0.0
            return score, "routellm_mf"
        except Exception as e:
            print(f"[Router] RouteLLM route() failed ({e}), falling back to KNN", flush=True)

    if vec is not None and qdrant is not None:
        return knn_classify(qdrant, vec), "knn_router"

    return 0.5, "default"


def knn_classify(qdrant, vec: list, top_k: int = 5) -> float:
    """Fallback: KNN vote on routing_examples collection in Qdrant."""
    try:
        results = qdrant.query_points(
            collection_name="routing_examples",
            query=vec,
            limit=top_k,
        )
        votes = [r.payload.get("label", "heavy") for r in results.points]
        if not votes:
            return 0.5
        return votes.count("heavy") / len(votes)
    except Exception:
        return 0.5


def get_available_providers() -> list[str]:
    available = []
    if os.getenv("GROQ_API_KEY"):
        available += ["fast-groq", "heavy-groq"]
    if os.getenv("GEMINI_API_KEY"):
        available += ["fast-gemini", "heavy-gemini"]
    if os.getenv("OPENAI_API_KEY"):
        available += ["fast-openai", "heavy-openai"]
    if os.getenv("ANTHROPIC_API_KEY"):
        available += ["fast-anthropic", "heavy-anthropic"]
    return available or ["heavy-groq"]


# ── Verified-key tracking (for cost-baseline estimation only) ────────────────
# A key merely being present in the environment doesn't mean it authenticates
# (e.g. a placeholder/fake value pasted into the dashboard). Routing itself
# still uses get_available_providers() above unchanged -- a bad key there just
# fails the real call, same as before. But the "money saved" baseline must not
# be inflated by a provider the user doesn't actually have working access to,
# so baseline estimation uses this stricter, verified-only view instead.
#
# Tri-state per provider: True (confirmed working), False (explicitly checked
# and failed), or absent (never checked -- e.g. a key set directly in .env,
# bypassing the dashboard save flow that triggers validation). A provider that
# was never checked is treated as available, same as the old presence-only
# behavior, so .env-only setups aren't penalized. A provider that WAS checked
# and failed is always excluded, regardless of what other providers look like.
_provider_verification_state: dict[str, bool] = {}

_PROVIDER_ALIASES = [
    ("groq",      "GROQ_API_KEY",      ["fast-groq", "heavy-groq"]),
    ("gemini",    "GEMINI_API_KEY",    ["fast-gemini", "heavy-gemini"]),
    ("openai",    "OPENAI_API_KEY",    ["fast-openai", "heavy-openai"]),
    ("anthropic", "ANTHROPIC_API_KEY", ["fast-anthropic", "heavy-anthropic"]),
]


def set_provider_verified(provider: str, verified: bool):
    _provider_verification_state[provider] = verified


def get_verified_providers() -> list[str]:
    """Like get_available_providers(), but excludes any provider whose key was
    explicitly checked (via validate_provider_key) and failed to authenticate."""
    available = []
    for provider, env_var, aliases in _PROVIDER_ALIASES:
        if not os.getenv(env_var):
            continue
        if _provider_verification_state.get(provider) is False:
            continue  # checked and confirmed invalid -- never include
        available += aliases
    return available or ["heavy-groq"]


async def validate_provider_key(provider: str, key: str) -> tuple[bool, str]:
    """Fire one minimal real completion call to confirm a provider key
    authenticates. Returns (verified, human-readable reason)."""
    model = MODEL_MAP.get(f"fast-{provider}")
    if not model:
        return False, f"Unknown provider '{provider}'"
    try:
        import litellm
        await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=1,
            api_key=key,
        )
        return True, "Key verified"
    except litellm.AuthenticationError:
        return False, "Authentication failed: invalid API key"
    except litellm.RateLimitError:
        return True, "Key valid (rate-limited during verification call)"
    except Exception as e:
        return False, f"Could not verify key: {type(e).__name__}"


def pick_provider(available: list[str], complexity_score: float) -> str:
    config = load_routing_config()
    threshold = config.get("complexity_threshold", 0.5)
    tier = "heavy" if complexity_score >= threshold else "fast"

    priority_list = config.get("tiers", {}).get(tier, [])
    # Use priority order from config, filtered to only what's available
    ordered_candidates = [p for p in priority_list if p in available]

    if not ordered_candidates:
        # Fall back to cost-rank ordering when no priority entries are available
        ordered_candidates = sorted(
            [p for p in available if p.startswith(tier)],
            key=lambda p: PROVIDER_COST_RANK.get(p, 999),
        )

    if not ordered_candidates:
        ordered_candidates = sorted(available, key=lambda p: PROVIDER_COST_RANK.get(p, 999))

    return ordered_candidates[0] if ordered_candidates else "heavy-groq"


def get_costliest_available_model(available: list[str]) -> str:
    """Returns the litellm model string for the most expensive model in `available`."""
    try:
        from litellm import cost_per_token
        best_alias = available[0]
        best_cost = 0.0
        for alias in available:
            model = MODEL_MAP.get(alias)
            if not model:
                continue
            try:
                _, out = cost_per_token(
                    model=model, prompt_tokens=1000, completion_tokens=500
                )
                if out > best_cost:
                    best_cost = out
                    best_alias = alias
            except Exception:
                continue
        return MODEL_MAP.get(best_alias, "groq/llama-3.3-70b-versatile")
    except Exception:
        return "groq/llama-3.3-70b-versatile"


def compute_routing_save(
    chosen: str, available: list[str], prompt_tokens: int, completion_tokens: int
) -> float:
    """Estimate USD saved vs calling the costliest available model directly."""
    try:
        from litellm import cost_per_token
        baseline_model = get_costliest_available_model(available)
        chosen_model = MODEL_MAP.get(chosen, "groq/llama-3.1-8b-instant")
        base_in, base_out = cost_per_token(
            model=baseline_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        cho_in, cho_out = cost_per_token(
            model=chosen_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return max(0.0, (base_in + base_out) - (cho_in + cho_out))
    except Exception:
        return 0.0
