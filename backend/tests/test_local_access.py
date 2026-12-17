"""Local access guard: token, loopback Host and Origin checks; off when no token is configured."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.local_access import LocalAccessMiddleware

TOKEN = "t" * 64


def _client(token=TOKEN, host="127.0.0.1:8123"):
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/ocr/extract")
    def extract():
        return {"ok": True}

    @app.get("/shares/{tok}")
    def share(tok: str):
        return {"tok": tok}

    app.add_middleware(LocalAccessMiddleware, token=token, allowed_origins=["app://medintel"])
    return TestClient(app, base_url=f"http://{host}")


def test_without_a_configured_token_nothing_changes():
    c = _client(token="")
    assert c.post("/ocr/extract").status_code == 200
    assert _client(token="", host="evil.example").post("/ocr/extract").status_code == 200


def test_token_is_required_for_the_engine_but_not_for_liveness():
    c = _client()
    assert c.get("/health").status_code == 200
    r = c.post("/ocr/extract")
    assert r.status_code == 401 and r.json()["error"]["code"] == "LOCAL_TOKEN_REQUIRED"
    assert c.post("/ocr/extract", headers={"X-MedIntel-Token": "wrong"}).status_code == 401
    assert c.post("/ocr/extract", headers={"X-MedIntel-Token": TOKEN}).status_code == 200


def test_share_links_carry_their_own_capability():
    assert _client().get("/shares/abc").status_code == 200


def test_rebinding_host_is_refused_even_with_the_token():
    r = _client(host="evil.example:8123").post("/ocr/extract", headers={"X-MedIntel-Token": TOKEN})
    assert r.status_code == 403 and r.json()["error"]["code"] == "HOST_NOT_ALLOWED"
    assert _client(host="localhost:8123").post("/ocr/extract", headers={"X-MedIntel-Token": TOKEN}).status_code == 200


def test_foreign_origin_is_refused_and_the_app_origin_allowed():
    c = _client()
    r = c.post("/ocr/extract", headers={"X-MedIntel-Token": TOKEN, "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
    assert c.post("/ocr/extract", headers={"X-MedIntel-Token": TOKEN, "Origin": "app://medintel"}).status_code == 200
    # A page elsewhere cannot even run a request against the engine, token or not
    assert c.get("/health", headers={"Origin": "https://evil.example"}).status_code == 403
