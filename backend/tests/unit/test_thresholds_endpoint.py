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
