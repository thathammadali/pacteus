"""Memory embeddings are produced by the backend itself; no model server (LM Studio etc.) is involved."""
from __future__ import annotations

import time

import pytest
from test_llm_providers import SECRET, api, vendor  # noqa: F401  (fixtures)

from app.agent.providers import local_embedder, registry
from app.memory import service as mem


class FakeModel:
    created = 0

    def __init__(self):
        FakeModel.created += 1

    def embed(self, texts):
        for t in texts:
            yield [float(len(t) % 7) / 7.0] * 768


@pytest.fixture()
def fake_builtin(monkeypatch, tmp_path):
    FakeModel.created = 0
    monkeypatch.setenv("PACTEUS_MODEL_DIR", str(tmp_path))
    meta = local_embedder.MODELS[local_embedder.DEFAULT_MODEL]
    f = tmp_path / "embeddings" / f"models--{meta['repo'].replace('/', '--')}" / "snapshots" / "abc" / meta["file"]
    f.parent.mkdir(parents=True)
    f.write_bytes(b"onnx")
    monkeypatch.setattr(local_embedder.LocalEmbedder, "installed", staticmethod(lambda: True))
    monkeypatch.setattr(local_embedder.LocalEmbedder, "_create", lambda self, model: FakeModel())
    local_embedder.LOCAL.unload()
    mem._fetch_embedding_cached.cache_clear()
    mem._embed_backoff_until = 0.0
    return FakeModel


def test_default_needs_no_model_server_whatever_the_chat_vendor(api, vendor, fake_builtin):
    # Claude as the chat vendor, LM Studio pointing at nothing: memories are still embedded (by the backend).
    api.put("/api/v1/llm/config", json={"provider": "anthropic", "base_url": vendor.base, "api_key": SECRET})
    api.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": "http://127.0.0.1:9"})
    api.put("/api/v1/llm/config", json={"provider": "anthropic"})
    before = len(vendor.requests)
    vec = mem.embed_text("remind me to call the dentist")
    assert vec is not None and len(vec) == 768
    assert len(vendor.requests) == before  # nothing was sent to any vendor
    assert fake_builtin.created == 1
    assert mem.embed_text("remind me to call the dentist") == vec  # memoised, no second load


def test_model_is_unloaded_after_keep_loaded_s(api, fake_builtin):
    api.put("/api/v1/llm/config", json={"embedding_keep_loaded_s": 1})
    mem.embed_text("hello world")
    assert local_embedder.LOCAL.status(local_embedder.DEFAULT_MODEL)["loaded"] is True
    time.sleep(1.6)
    assert local_embedder.LOCAL.status(local_embedder.DEFAULT_MODEL)["loaded"] is False


def test_zero_keep_loaded_unloads_immediately(api, fake_builtin):
    api.put("/api/v1/llm/config", json={"embedding_keep_loaded_s": 0})
    mem.embed_text("hello world")
    assert local_embedder.LOCAL.status(local_embedder.DEFAULT_MODEL)["loaded"] is False


def test_not_downloaded_falls_back_to_keyword_search_and_says_why(api, monkeypatch, tmp_path):
    monkeypatch.setenv("PACTEUS_MODEL_DIR", str(tmp_path / "empty"))
    monkeypatch.setattr(local_embedder.LocalEmbedder, "installed", staticmethod(lambda: True))
    mem._fetch_embedding_cached.cache_clear(); mem._embed_backoff_until = 0.0
    assert mem.embed_text("hello") is None
    assert "download" in (mem.get_last_embedding_error() or "").lower()


def test_not_installed_message(api, monkeypatch):
    monkeypatch.setattr(local_embedder.LocalEmbedder, "installed", staticmethod(lambda: False))
    mem._fetch_embedding_cached.cache_clear(); mem._embed_backoff_until = 0.0
    assert mem.embed_text("hello") is None
    assert "fastembed" in (mem.get_last_embedding_error() or "")


def test_config_view_and_updates(api, fake_builtin):
    cfg = api.get("/api/v1/llm/config").json()
    be = cfg["builtin_embedding"]
    assert cfg["embedding_provider"] == "builtin" and be["model"] == local_embedder.DEFAULT_MODEL
    assert be["downloaded"] is True and len(be["models"]) == 3 and be["keep_loaded_s"] == 120
    r = api.put("/api/v1/llm/config", json={"embedding_model": "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"})
    assert r.json()["builtin_embedding"]["model"].endswith("multilingual-mpnet-base-v2")
    assert registry.get_runtime().embedding_model.endswith("multilingual-mpnet-base-v2")
    assert api.put("/api/v1/llm/config", json={"embedding_model": "nope/nope"}).status_code == 400
    assert api.get("/api/v1/llm/embeddings/status").json()["downloaded"] is False  # the multilingual model is not on disk


def test_embeddings_routes(api, fake_builtin):
    assert api.get("/api/v1/llm/embeddings/status").json()["downloaded"] is True
    assert api.post("/api/v1/llm/embeddings/prepare").status_code == 200
    assert api.post("/api/v1/llm/embeddings/unload").json() == {"ok": True}


def test_aembed_uses_the_builtin_engine(api, fake_builtin):
    import asyncio

    from app.agent.providers.pydantic_ai_provider import PydanticAIProvider

    out = asyncio.run(PydanticAIProvider().embed_texts(["a", "bb"]))
    assert len(out) == 2 and len(out[0]) == 768
