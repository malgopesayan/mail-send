"""Regression coverage for parallel LinkedIn processing and provider fallback."""
import threading
from types import SimpleNamespace

import pipeline
import llm


def test_groq_cooldown_still_allows_fallback(monkeypatch):
    router = llm.LLM("cooldown-test", {"llm_provider": "auto"},
                     {"groq_keys": ["groq-test"], "nvidia_key": "nvidia-test"})
    monkeypatch.setitem(llm._groq_dead_until, router.uid, llm.time.time() + 60)
    monkeypatch.setattr(router, "_nvidia", lambda *a: (_ for _ in ()).throw(RuntimeError("unavailable")))
    monkeypatch.setattr(router, "_groq", lambda *a: '{"is_job_post": false}')
    assert router.complete("chat", [], json_mode=True, required_keys=("is_job_post",))
    assert router.last_used == "groq"


def test_invalid_json_types():
    assert not llm.valid_json({"is_job_post": "false"}, ("is_job_post",))
    assert not llm.valid_json({"is_job_post": True}, ("is_job_post",))
    assert llm.valid_json({"is_job_post": False}, ("is_job_post",))


def test_queue_retries_all_failed_items_without_dropping(monkeypatch):
    items = [{"id": str(i), "content": str(i), "attempts": 9} for i in range(12)]
    pending = {item["id"] for item in items}
    calls = {}
    lock = threading.Lock()
    barrier = threading.Barrier(4)
    ctx = SimpleNamespace(uid="test", settings={"min_score": 40}, user={"keywords": []},
                          profile="", cand={}, secrets={}, stats={"checked": 0, "pending": 0},
                          log=lambda *a: None, need_profile_warning=lambda: None,
                          stopped=lambda: False, wait=lambda _: False)
    monkeypatch.setattr(pipeline.db, "list_jobs", lambda _: [])
    monkeypatch.setattr(pipeline.db, "get_seen", lambda _: [])
    monkeypatch.setattr(pipeline.db, "save_seen", lambda *_: None)
    monkeypatch.setattr(pipeline.db, "queue_remove", lambda _, key: pending.remove(key))
    monkeypatch.setattr(pipeline.db, "queue_update", lambda *_: None)
    monkeypatch.setattr(pipeline.db, "queue_count", lambda _: len(pending))
    monkeypatch.setattr(pipeline.matching, "prefilter_post", lambda *_: "")
    monkeypatch.setattr(pipeline, "judge_post", lambda *_: "not a job post")
    monkeypatch.setattr(pipeline, "LLM", lambda *a, **kw: object())

    def extract(_, content, *args):
        with lock:
            calls[content] = calls.get(content, 0) + 1
            attempt = calls[content]
        if int(content) < 4 and attempt == 1:
            barrier.wait(timeout=5)
            raise RuntimeError("temporary provider error")
        if content == "11":
            raise RuntimeError("persistent provider error")
        return {"is_job_post": False}

    monkeypatch.setattr(pipeline.ai, "extract_from_post", extract)
    assert not pipeline.process_queue(ctx, items)
    assert pending == {"11"}
    assert ctx.stats == {"checked": 11, "pending": 1}
    assert calls["0"] == 2 and calls["10"] == 1 and calls["11"] == 3
