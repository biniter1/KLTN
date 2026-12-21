"""Client LLM 1-hành-động của agent v2 (không gọi mạng: client giả)."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from tier2_agent.v2.llm import ACTION_TOOL, AnthropicStepClient, OpenAIStepClient, client_from_env


class FakeOpenAI:
    def __init__(self, args):
        self.kw = None
        self.chat = NS(completions=NS(create=self._create))
        self.args = args

    def _create(self, **kw):
        self.kw = kw
        call = NS(function=NS(name=ACTION_TOOL, arguments=json.dumps(self.args)))
        return NS(model="gpt-x", choices=[NS(message=NS(tool_calls=[call]))],
                  usage=NS(prompt_tokens=120, completion_tokens=7, prompt_tokens_details=NS(cached_tokens=20)))


class FakeAnthropic:
    def __init__(self, args):
        self.kw = None
        self.messages = NS(create=self._create)
        self.args = args

    def _create(self, **kw):
        self.kw = kw
        return NS(model="claude-x", content=[NS(type="tool_use", name=ACTION_TOOL, input=self.args)],
                  usage=NS(input_tokens=100, cache_read_input_tokens=10, output_tokens=5))


def test_openai_step_forces_function_and_records_usage():
    fake = FakeOpenAI({"thought": "t", "action": "submit"})
    c = OpenAIStepClient("k", "gpt-4.1", client=fake)
    assert c.step("sys", "user", {"type": "object"}) == {"thought": "t", "action": "submit"}
    assert fake.kw["temperature"] == 0 and fake.kw["tool_choice"]["function"]["name"] == ACTION_TOOL
    assert c.last_usage == {"model": "gpt-x", "input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 7}
    with pytest.raises(ValueError):
        OpenAIStepClient("k", "", client=fake)


def test_anthropic_step():
    fake = FakeAnthropic({"thought": "t", "action": "call_tool"})
    c = AnthropicStepClient("k", "claude-x", client=fake)
    assert c.step("sys", "user", {"type": "object"})["action"] == "call_tool"
    assert fake.kw["tool_choice"] == {"type": "tool", "name": ACTION_TOOL}
    assert c.last_usage["input_tokens"] == 110


def test_missing_tool_call_raises():
    fake = FakeOpenAI({})
    fake.chat.completions.create = lambda **kw: NS(model="m", choices=[NS(message=NS(tool_calls=None))], usage=None)
    with pytest.raises(ValueError):
        OpenAIStepClient("k", "m", client=fake).step("s", "u", {})


def test_client_from_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("TIER2_PROVIDER", "openai")
    with pytest.raises(RuntimeError, match="export OPENAI_API_KEY"):
        client_from_env()
    monkeypatch.setenv("TIER2_PROVIDER", "nope")
    with pytest.raises(RuntimeError):
        client_from_env()


def test_multi_function_mode_openai_and_anthropic():
    specs = [{"name": "read_file", "description": "d", "parameters": {"type": "object"}},
             {"name": "submit_evidence", "description": "d", "parameters": {"type": "object"}}]
    fake = FakeOpenAI({})
    call = NS(function=NS(name="read_file", arguments=json.dumps({"thought": "t", "path": "a.py"})))
    fake.chat.completions.create = lambda **kw: (setattr(fake, "kw", kw) or
                                                 NS(model="m", choices=[NS(message=NS(tool_calls=[call]))], usage=None))
    out = OpenAIStepClient("k", "m", client=fake).step("s", "u", specs)
    assert out == {"tool": "read_file", "args": {"thought": "t", "path": "a.py"}}
    assert fake.kw["tool_choice"] == "required" and fake.kw["parallel_tool_calls"] is False
    assert [t["function"]["name"] for t in fake.kw["tools"]] == ["read_file", "submit_evidence"]
    fa = FakeAnthropic({"thought": "t"})
    fa.messages.create = lambda **kw: (setattr(fa, "kw", kw) or NS(model="c", usage=None, content=[
        NS(type="tool_use", name="submit_evidence", input={"thought": "t", "evidences": []})]))
    out = AnthropicStepClient("k", "c", client=fa).step("s", "u", specs)
    assert out["tool"] == "submit_evidence" and fa.kw["tool_choice"]["type"] == "any"
