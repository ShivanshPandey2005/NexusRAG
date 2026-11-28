import io, os, pytest
from types import SimpleNamespace
from fastapi.testclient import TestClient
from backend.main import app
from backend import llm, auth
from backend.rate_limiter import rate_limiter

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_rl():
    rate_limiter.local_history.clear()
    yield


def signup(email, name="T"):
    r = client.post("/api/v1/auth/signup", json={"name": name, "email": email, "password": "password123"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def upload(h, kb, name, text):
    return client.post("/api/v1/ingest/upload", headers=h, data={"kb_id": kb, "kb_name": kb},
                       files={"file": (name, io.BytesIO(text.encode()), "text/plain")})


class FakeClient:
    def __init__(self, text):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._c))
        self.text, self.calls = text, []

    def _c(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.text))],
                               usage=SimpleNamespace(total_tokens=42))


def test_auth_required():
    assert client.post("/api/v1/query", json={"query": "x", "kb_id": "a"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer abc.def.ghi"}).status_code == 401


def test_login_real_password_check():
    signup("a@x.com")
    assert client.post("/api/v1/auth/login", json={"email": "a@x.com", "password": "wrongpass1"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "nobody@x.com", "password": "password123"}).status_code == 401
    r = client.post("/api/v1/auth/login", json={"email": "A@x.com", "password": "password123"})
    assert r.status_code == 200 and r.json()["token"]
    assert client.post("/api/v1/auth/signup", json={"name": "T", "email": "a@x.com", "password": "password123"}).status_code == 409
    assert client.post("/api/v1/auth/signup", json={"name": "T", "email": "b@x.com", "password": "short"}).status_code == 400


def test_token_tamper_and_expiry():
    t = auth.sign_token("u1", "e@x.com", "E")
    assert auth.verify_token(t)["sub"] == "u1"
    h, p, s = t.split(".")
    assert auth.verify_token(f"{h}.{p}.{s[:-2]}aa") is None
    assert auth.verify_token(auth.sign_token("u1", "e@x.com", "E", ttl=-5)) is None


def test_upload_path_traversal_sanitized():
    h = signup("c@x.com")
    r = upload(h, "kb", "../../../tmp/evil.txt", "Cats are mammals that purr.")
    assert r.status_code == 200
    assert r.json()["filename"] == "evil.txt"
    assert not os.path.exists("/tmp/evil.txt")
    assert upload(h, "kb", "x.exe", "boom").status_code == 400


def test_kb_isolation_between_users():
    h1, h2 = signup("u1@x.com"), signup("u2@x.com")
    assert upload(h1, "shared", "secret.txt", "The launch code is zebra seven nine.").status_code == 200
    r1 = client.post("/api/v1/query", headers=h1, json={"query": "launch code zebra", "kb_id": "shared"}).json()
    r2 = client.post("/api/v1/query", headers=h2, json={"query": "launch code zebra", "kb_id": "shared"}).json()
    assert any("zebra" in c["snippet"] for c in r1["citations"])
    assert r2["citations"] == []


def test_query_calls_llm_with_context_and_validates(monkeypatch):
    h = signup("d@x.com")
    upload(h, "kb", "pets.txt", "Dogs are loyal animals that bark loudly at strangers.")
    fake = FakeClient("Dogs are loyal and bark [1].")
    monkeypatch.setattr(llm, "_get_client", lambda: fake)
    r = client.post("/api/v1/query", headers=h, json={"query": "what are dogs like", "kb_id": "kb"}).json()
    assert r["generation_mode"] == "llm" and r["response"] == "Dogs are loyal and bark [1]."
    assert fake.calls and "Dogs are loyal animals" in fake.calls[0]["messages"][1]["content"]
    assert r["tokens_used"] == 42


def test_bad_citation_triggers_retry_then_terminates(monkeypatch):
    h = signup("e@x.com")
    upload(h, "kb", "pets.txt", "Dogs are loyal animals that bark loudly at strangers.")
    fake = FakeClient("Dogs are great [9].")
    monkeypatch.setattr(llm, "_get_client", lambda: fake)
    r = client.post("/api/v1/query", headers=h, json={"query": "what are dogs like", "kb_id": "kb"})
    assert r.status_code == 200  # no infinite retry / recursion error
    assert len(fake.calls) == 2  # initial + 1 retry, then stops


def test_extractive_fallback_is_honest():
    h = signup("f@x.com")
    upload(h, "kb", "pets.txt", "Dogs are loyal animals that bark loudly at strangers.")
    r = client.post("/api/v1/query", headers=h, json={"query": "what are dogs like", "kb_id": "kb"}).json()
    assert r["generation_mode"] == "extractive"
    assert "No AI-written answer was generated" in r["response"] and "high confidence" not in r["response"]


def test_rate_limit_ignores_xff_uses_trusted_header(monkeypatch):
    from backend.config import settings
    monkeypatch.setattr(settings, "TRUSTED_IP_HEADER", "true-client-ip")
    rate_limiter.limit = 3
    try:
        # rotating spoofed X-Forwarded-For must NOT evade the limit
        codes = [client.post("/api/v1/auth/login", json={"email": "z@z.com", "password": "password123"},
                             headers={"x-forwarded-for": f"9.9.9.{i}, 1.2.3.4"}).status_code for i in range(5)]
        assert codes[-1] == 429
        # a different real client (edge-set header) has its own bucket
        r = client.post("/api/v1/auth/login", json={"email": "z@z.com", "password": "password123"},
                        headers={"true-client-ip": "8.8.8.8"})
        assert r.status_code != 429
    finally:
        rate_limiter.limit = 60


def test_metrics_are_real_not_static():
    h = signup("g@x.com")
    m = client.get("/api/v1/observability/metrics", headers=h).json()["metrics"]
    assert "total_queries" in m and "GPT-4o" not in str(m)


def test_multi_kb_and_legacy_owner(monkeypatch):
    from backend.config import settings
    from backend.vector_store import vector_store
    h = signup("owner@x.com")
    upload(h, "kb1", "a.txt", "Alpha project uses quokka routing.")
    upload(h, "kb2", "b.txt", "Beta project uses wombat caching.")
    r = client.post("/api/v1/query", headers=h, json={"query": "quokka wombat", "kb_id": "kb1", "kb_ids": ["kb1", "kb2"]}).json()
    names = " ".join(c["snippet"] for c in r["citations"])
    assert "quokka" in names and "wombat" in names
    # legacy (pre-auth, unscoped) data: unreachable by default, reachable by configured owner only
    vector_store.upsert_chunks("nexusrag", [{"content": "Legacy platypus telemetry doc.", "chunk_index": 0, "token_count": 5}], "legacykb", "doc-legacy", {"name": "old.txt", "kb_name": "legacykb"})
    q = {"query": "platypus telemetry", "kb_id": "legacykb"}
    assert client.post("/api/v1/query", headers=h, json=q).json()["citations"] == []
    monkeypatch.setattr(settings, "LEGACY_OWNER_EMAIL", "owner@x.com")
    assert any("platypus" in c["snippet"] for c in client.post("/api/v1/query", headers=h, json=q).json()["citations"])
    other = signup("other@x.com")
    assert client.post("/api/v1/query", headers=other, json=q).json()["citations"] == []


def test_ip_header_not_trusted_by_default():
    # default config: a client-set True-Client-IP must not create separate buckets
    rate_limiter.limit = 3
    try:
        codes = [client.post("/api/v1/auth/login", json={"email": "z@z.com", "password": "password123"},
                             headers={"true-client-ip": f"7.7.7.{i}"}).status_code for i in range(5)]
        assert codes[-1] == 429
    finally:
        rate_limiter.limit = 60


def test_llm_daily_budget_falls_back_to_excerpts(monkeypatch):
    from backend.config import settings
    monkeypatch.setattr(settings, "LLM_DAILY_LIMIT_PER_USER", 1)
    llm._usage.update({"day": "", "total": 0, "users": {}})
    h = signup("budget@x.com")
    upload(h, "kb", "pets.txt", "Dogs are loyal animals that bark loudly at strangers.")
    fake = FakeClient("Dogs are loyal [1].")
    monkeypatch.setattr(llm, "_get_client", lambda: fake)
    q = {"query": "what are dogs like", "kb_id": "kb"}
    assert client.post("/api/v1/query", headers=h, json=q).json()["generation_mode"] == "llm"
    assert client.post("/api/v1/query", headers=h, json=q).json()["generation_mode"] == "extractive"
    assert len(fake.calls) == 1


def test_production_requires_auth_secret():
    import subprocess, sys
    env = dict(os.environ, RENDER="true", AUTH_SECRET="short")
    r = subprocess.run([sys.executable, "-c", "import backend.auth"], env=env, capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    assert r.returncode != 0 and "AUTH_SECRET" in r.stderr
    env["AUTH_SECRET"] = "x" * 40
    r = subprocess.run([sys.executable, "-c", "import backend.auth"], env=env, capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    assert r.returncode == 0, r.stderr[-300:]


def test_key_ignored_without_paid_flag():
    import subprocess, sys, os
    env = dict(os.environ, OPENAI_API_KEY="sk-test", ALLOW_PAID_OPENAI="")
    out = subprocess.run([sys.executable, "-c", "from backend.config import settings; print(repr(settings.OPENAI_API_KEY))"], capture_output=True, text=True, env=env)
    assert out.stdout.strip() == "''", out.stdout + out.stderr


def test_dense_search_disabled_without_real_embeddings():
    from backend.vector_store import vector_store
    from backend.embeddings import embedding_service
    assert embedding_service.semantic is False
    assert embedding_service.dense_kind == "hash-fallback"
    assert vector_store.query_dense("any", "hello", "kb") == []


def test_health_reports_memory_fallback_as_degraded_not_persistent():
    r = client.get("/health").json()
    assert r["status"] == "degraded"
    assert r["persistent"] is False
    assert r["vector_store"]["qdrant"] in ("memory_fallback", "unreachable_memory_fallback")


def test_metrics_are_scoped_per_user():
    a = signup("ma@x.com")
    b = signup("mb@x.com")
    upload(a, "kbm", "m.txt", "Metrics isolation text about quokkas.")
    before_b = client.get("/api/v1/observability/metrics", headers=b).json()["metrics"]["total_queries"]
    before_a = client.get("/api/v1/observability/metrics", headers=a).json()["metrics"]["total_queries"]
    client.post("/api/v1/query", headers=a, json={"query": "quokkas", "kb_id": "kbm"})
    after_a = client.get("/api/v1/observability/metrics", headers=a).json()["metrics"]["total_queries"]
    after_b = client.get("/api/v1/observability/metrics", headers=b).json()["metrics"]["total_queries"]
    assert after_a == before_a + 1
    assert after_b == before_b
