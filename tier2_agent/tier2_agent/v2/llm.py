"""Client LLM cho agent v2: mỗi lần gọi trả đúng 1 hành động JSON (TIER2_AGENT_V2.md mục 4).

Cùng kỹ thuật với `llm/client.py`: 1 function/tool ảo mang JSON schema của hành động, ép
`tool_choice` gọi đúng nó, đọc đối số ra. temperature=0. Không dùng chung `ModelContext` của
Brain cũ vì đầu vào của v2 là câu hỏi + lịch sử tool, không phải hypothesis.

Khoá API lấy từ biến môi trường do người dùng tự đặt (OPENAI_API_KEY / ANTHROPIC_API_KEY),
không bao giờ ghi ra log.
"""

from __future__ import annotations

import json
import os
from typing import Callable, Optional, Protocol

ACTION_TOOL = "next_action"


class StepClient(Protocol):
    last_usage: Optional[dict]

    def step(self, system: str, user: str, schema: dict) -> dict:
        """Trả dict hành động thô (chưa validate)."""
        ...


class OpenAIStepClient:
    def __init__(self, api_key: str, model: str, client=None, max_tokens: int = 2048):
        if not model:
            raise ValueError("cần tên model (TIER2_MODEL)")
        self.model = model
        self.max_tokens = max_tokens
        self.last_usage: Optional[dict] = None
        if client is None:
            import openai

            client = openai.OpenAI(api_key=api_key)
        self._client = client

    def step(self, system: str, user: str, schema) -> dict:
        """schema là list -> mỗi phần tử 1 hàm, bắt gọi đúng 1 hàm, trả {"tool","args"};
        schema là dict -> kiểu cũ 1 hàm next_action, trả dict đối số."""
        multi = isinstance(schema, list)
        tools = ([{"type": "function", "function": f} for f in schema] if multi else
                 [{"type": "function", "function": {"name": ACTION_TOOL, "description": "Hành động tiếp theo.",
                                                    "parameters": schema}}])
        extra = ({"tool_choice": "required", "parallel_tool_calls": False} if multi else
                 {"tool_choice": {"type": "function", "function": {"name": ACTION_TOOL}}})
        resp = self._client.chat.completions.create(
            model=self.model,
            max_completion_tokens=self.max_tokens,
            temperature=0,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            tools=tools,
            **extra,
        )
        usage = getattr(resp, "usage", None)
        if usage is not None:
            details = getattr(usage, "prompt_tokens_details", None)
            cached = (getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
            self.last_usage = {"model": getattr(resp, "model", None) or self.model,
                               "input_tokens": (getattr(usage, "prompt_tokens", 0) or 0),
                               "cached_input_tokens": cached,
                               "output_tokens": getattr(usage, "completion_tokens", 0) or 0}
        for choice in resp.choices or []:
            for call in getattr(choice.message, "tool_calls", None) or []:
                if multi:
                    return {"tool": call.function.name, "args": json.loads(call.function.arguments or "{}")}
                if call.function.name == ACTION_TOOL:
                    return json.loads(call.function.arguments)
        raise ValueError("phản hồi không có tool_call")


class AnthropicStepClient:
    def __init__(self, api_key: str, model: str, client=None, max_tokens: int = 2048):
        self.model = model
        self.max_tokens = max_tokens
        self.last_usage: Optional[dict] = None
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
        self._client = client

    def step(self, system: str, user: str, schema) -> dict:
        multi = isinstance(schema, list)
        tools = ([{"name": f["name"], "description": f["description"], "input_schema": f["parameters"]}
                  for f in schema] if multi else
                 [{"name": ACTION_TOOL, "description": "Hành động tiếp theo.", "input_schema": schema}])
        choice = ({"type": "any", "disable_parallel_tool_use": True} if multi else
                  {"type": "tool", "name": ACTION_TOOL})
        msg = self._client.messages.create(
            model=self.model, max_tokens=self.max_tokens, temperature=0, system=system,
            tools=tools, tool_choice=choice, messages=[{"role": "user", "content": user}],
        )
        usage = getattr(msg, "usage", None)
        if usage is not None:
            self.last_usage = {"model": getattr(msg, "model", None) or self.model,
                               "input_tokens": (getattr(usage, "input_tokens", 0) or 0)
                               + (getattr(usage, "cache_read_input_tokens", 0) or 0),
                               "cached_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
                               "output_tokens": getattr(usage, "output_tokens", 0) or 0}
        for block in msg.content:
            if getattr(block, "type", None) == "tool_use":
                if multi:
                    return {"tool": block.name, "args": dict(block.input or {})}
                if block.name == ACTION_TOOL:
                    return block.input
        raise ValueError("phản hồi không có tool_use")


class ScriptedStepClient:
    """Cho test: trả lần lượt từng hành động, hoặc gọi fn(system, user, schema)."""

    def __init__(self, script: Optional[list] = None, fn: Optional[Callable] = None, usage: int = 1000):
        self.script = list(script or [])
        self.fn = fn
        self.usage = usage
        self.calls: list[tuple[str, str]] = []
        self.last_usage: Optional[dict] = None

    def step(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append((system, user))
        self.last_usage = {"model": "scripted", "input_tokens": self.usage, "cached_input_tokens": 0,
                           "output_tokens": 50}
        if self.fn is not None:
            return self.fn(system, user, schema)
        if not self.script:
            raise IndexError("hết kịch bản")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client_from_env() -> StepClient:
    """TIER2_PROVIDER=openai|anthropic, TIER2_MODEL=<tên model>; khoá trong OPENAI_API_KEY/ANTHROPIC_API_KEY."""
    provider = os.environ.get("TIER2_PROVIDER", "openai").lower()
    model = os.environ.get("TIER2_MODEL", "")
    if provider == "openai":
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise RuntimeError('chưa đặt OPENAI_API_KEY (export OPENAI_API_KEY="...")')
        return OpenAIStepClient(key, model)
    if provider == "anthropic":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError('chưa đặt ANTHROPIC_API_KEY (export ANTHROPIC_API_KEY="...")')
        return AnthropicStepClient(key, model)
    raise RuntimeError(f"TIER2_PROVIDER lạ: {provider}")
