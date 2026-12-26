"""OpenAI-compatible streaming transport. No SDK or agent framework."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Callable

import httpx

from .config import Settings
from .store import uid


@dataclass
class Call:
    id: str
    name: str
    arguments: str

    def message(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class Reply:
    text: str = ""
    calls: list[Call] = field(default_factory=list)
    usage: dict = field(default_factory=dict)


class ModelError(Exception):
    def __init__(self, message, retry=False):
        self.retry = retry
        super().__init__(message)


class StreamParser:
    """Assemble deltas by index. Keep public text, discard any private reasoning fields."""

    def __init__(self):
        self.text = []
        self.fragments = {}
        self.usage = {}
        self.stop = None
        self.done = False
        self.size = 0

    def receive(self, line: str):
        if not line.startswith("data:"):
            return ""
        data = line[5:].strip()
        if data == "[DONE]":
            self.done = True
            return ""
        event = json.loads(data)
        if "error" in event:
            raise ModelError("模型服务在生成过程中返回错误", True)
        usage = event.get("usage") or {}
        for key in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "prompt_cache_hit_tokens",
        ):
            if type(usage.get(key)) is int:
                self.usage[key] = usage[key]
        if not event.get("choices"):
            return ""
        choice = event["choices"][0]
        if choice.get("finish_reason"):
            self.stop = choice["finish_reason"]
        delta = choice.get("delta") or {}
        text = delta.get("content") or ""
        self.size += len(text)
        if text:
            self.text.append(text)
        for call in delta.get("tool_calls") or []:
            index = call["index"]
            if type(index) is not int or not 0 <= index < 8:
                raise ModelError("单次模型决策最多调用 8 个工具")
            item = self.fragments.setdefault(index, ["", "", ""])
            fn = call.get("function") or {}
            for i, piece in enumerate((call.get("id"), fn.get("name"), fn.get("arguments"))):
                if piece:
                    self.size += len(piece)
                    item[i] += piece
        if self.size > 100_000:
            raise ModelError("模型输出过长，已停止")
        return text

    def finish(self):
        if not self.stop and not self.done:
            raise ModelError("模型连接中断，未收到完整结果", True)
        if self.stop and self.stop not in {"stop", "tool_calls"}:
            raise ModelError("模型输出达到上限或被服务截断，未执行不完整的操作")
        # [DONE] closes the transport. Only a completed tool decision permits effects.
        if self.fragments and self.stop != "tool_calls":
            raise ModelError("模型没有确认工具调用完成，未执行本次操作")
        calls = []
        seen = set()
        for _, (ident, name, args) in sorted(self.fragments.items()):
            if not ident:
                ident = "call_" + uid()
            if not name or len(name) > 100 or ident in seen or len(ident) > 150:
                raise ModelError("模型工具名称或调用标识无效")
            seen.add(ident)
            calls.append(Call(ident, name, args or "{}"))
        text = "".join(self.text).strip()
        if (not text and not calls) or (self.stop == "tool_calls" and not calls):
            raise ModelError("模型未给出可用答复", True)
        return Reply(text, calls, self.usage)


class ChatModel:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.cfg, self.client = settings, client

    async def complete(self, messages, schemas, on_text: Callable[[str], None]):
        if not self.cfg.key:
            raise ModelError("未配置模型密钥，请检查 DEEPSEEK_KEY_PATH 后重启服务")
        payload = {
            "model": self.cfg.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": 3072,
            "temperature": 0.2,
        }
        if schemas:
            payload.update(tools=schemas, tool_choice="auto")
        if self.cfg.api_base.split("/")[2] == "api.deepseek.com":
            payload["thinking"] = {"type": "disabled"}
        headers = {"Authorization": "Bearer " + self.cfg.key, "Accept": "text/event-stream"}
        parser = StreamParser()
        try:
            async with asyncio.timeout(self.cfg.model_timeout):
                async with self.client.stream(
                    "POST",
                    self.cfg.api_base + "/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=self.cfg.model_timeout,
                    follow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status != 200:
                        hint = {
                            401: "模型鉴权失败，请检查密钥",
                            402: "模型账户余额不足",
                            403: "模型服务拒绝访问",
                            404: "模型或接口地址不可用",
                            429: "模型服务限流，请稍后再试",
                        }.get(status, f"模型请求失败（HTTP {status}）")
                        raise ModelError(hint, status in {408, 429} or status >= 500)
                    async for line in response.aiter_lines():
                        chunk = parser.receive(line)
                        if chunk:
                            on_text(chunk)
                        if parser.done:
                            break
            return parser.finish()
        except (TimeoutError, httpx.HTTPError):
            raise ModelError("模型连接超时或网络中断", True) from None
        except (TypeError, KeyError, ValueError, AttributeError, IndexError):
            raise ModelError("模型响应格式异常，未执行不完整的操作") from None
