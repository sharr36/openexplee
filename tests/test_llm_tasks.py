"""Each task asks for its own size of Claude model, and a failed call does not wait on other servers."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.config import settings
from app.engine import llm


def test_task_tiers():
    settings.llm_task_tiers = ""
    assert llm.anthropic_model_for("people") == settings.anthropic_model_small
    assert llm.anthropic_model_for("email") == settings.anthropic_model_mid
    assert llm.anthropic_model_for("reply") == settings.anthropic_model_mid
    assert llm.anthropic_model_for(None) == settings.anthropic_model_mid
    settings.llm_task_tiers = "email=large, reply=small, people=huge"
    try:
        assert llm.anthropic_model_for("email") == settings.anthropic_model_large
        assert llm.anthropic_model_for("reply") == settings.anthropic_model_small
        assert llm.anthropic_model_for("people") == settings.anthropic_model_small  # unknown size is ignored
    finally:
        settings.llm_task_tiers = ""


def test_every_call_site_names_a_known_task():
    import re
    from pathlib import Path
    named = set()
    for path in Path("app").rglob("*.py"):
        named.update(re.findall(r'task="([a-z_]+)"', path.read_text()))
    assert named == set(llm.TASK_TIERS), named ^ set(llm.TASK_TIERS)


def _reply(text, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[
        SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)])


def _fake_client(plain, beta):
    client = SimpleNamespace(messages=SimpleNamespace(create=plain),
                             beta=SimpleNamespace(messages=SimpleNamespace(create=beta)))

    class Ctx:
        def __init__(self, **kw): pass
        async def __aenter__(self): return client
        async def __aexit__(self, *a): return False
    return Ctx


def test_anthropic_requests():
    import anthropic
    plain, beta = AsyncMock(return_value=_reply('{"fit": true}')), AsyncMock(return_value=_reply('[{"a": 1}]'))
    old = (settings.default_llm_provider, settings.anthropic_api_key, settings.llm_fallbacks)
    settings.default_llm_provider, settings.anthropic_api_key, settings.llm_fallbacks = "anthropic", "sk-ant-test", ""
    try:
        with patch.object(anthropic, "AsyncAnthropic", _fake_client(plain, beta)):
            assert asyncio.run(llm.call_llm_json("x", task="target_check")) == {"fit": True}
            sent = plain.await_args.kwargs
            assert sent["model"] == "claude-haiku-5-5" and sent["output_config"] == {"effort": "low"}
            assert "temperature" not in sent and "thinking" not in sent and not beta.await_count

            assert asyncio.run(llm.call_llm_json("x", task="reply")) == [{"a": 1}]
            sent = beta.await_args.kwargs
            assert sent["model"] == "claude-sonnet-5-5" and sent["fallbacks"] == "default"
            assert sent["betas"] == ["server-side-fallback-2026-07-01"]

            beta.return_value = _reply("", stop_reason="refusal")
            assert asyncio.run(llm.call_llm_json("x", task="email")) is None
    finally:
        settings.default_llm_provider, settings.anthropic_api_key, settings.llm_fallbacks = old


def test_no_fallback_unless_configured():
    tried = []

    async def cli(prompt, **kw):
        tried.append("claude_cli")

    async def compat(base, *a, **k):
        tried.append(base)

    old = (settings.default_llm_provider, settings.anthropic_api_key, settings.llm_fallbacks)
    settings.default_llm_provider, settings.anthropic_api_key = "anthropic", ""
    try:
        with patch.object(llm, "_call_claude_cli", cli), patch.object(llm, "_call_openai_compatible", compat):
            settings.llm_fallbacks = ""
            assert asyncio.run(llm.call_llm_json("x")) is None and tried == []
            settings.llm_fallbacks = "claude_cli,thor_ollama"
            assert asyncio.run(llm.call_llm_json("x")) is None
            assert tried == ["claude_cli", settings.thor_ollama_url]
    finally:
        settings.default_llm_provider, settings.anthropic_api_key, settings.llm_fallbacks = old
