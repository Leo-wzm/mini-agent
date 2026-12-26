"""The registry is the only bridge between model output and application effects."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from typing import Callable

import httpx
from pydantic import Field, ValidationError

from .actions import (
    Args,
    CalcArgs,
    DocsArgs,
    TodoArgs,
    calculate,
    change_todo,
    read_docs,
)
from .config import Settings
from .memory import Memory
from .network import SearchArgs, WeatherArgs, forecast, search_web
from .store import Store, clip, pack


class RecallArgs(Args):
    query: str = Field(
        default="", max_length=300, description="要查的实体或主题；仅按日期筛选可留空"
    )
    start: date | None = None
    end: date | None = None


class RememberArgs(Args):
    label: str = Field(
        min_length=1,
        max_length=48,
        description="稳定的具体主题，如 输出语言；修改旧偏好必须复用原主题名",
    )
    quote: str = Field(
        min_length=1, max_length=400, description="当前用户输入中可逐字找到的偏好、事实或约束原句"
    )


class PageArgs(Args):
    id: str = Field(pattern=r"^[a-f0-9]{16}$", description="先前工具结果的 artifact_id")
    offset: int = Field(default=0, ge=0, le=2_000_000, description="从 0 开始的字符偏移")


@dataclass(frozen=True)
class Scope:
    sid: str
    rid: str
    question: str


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[Args]
    run: Callable
    retry: bool = False

    def schema(self):
        parameters = self.params.model_json_schema()
        parameters.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }


def parse_args(tool: Tool, raw: str):
    if len(raw) > 12_000:
        raise ValueError("工具参数过长")
    try:
        return tool.params.model_validate_json(raw)
    except ValidationError as exc:
        e = exc.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, e["loc"])) or "参数"
        raise ValueError(f"{clip(field, 48)}: {clip(e['msg'], 140)}") from None


class Registry:
    def __init__(self, settings: Settings, store: Store, memory: Memory, http: httpx.AsyncClient):
        self.settings, self.store, self.memory, self.http = settings, store, memory, http
        self.tools = {}
        self.register(
            Tool(
                "todo",
                "当前会话待办。列出、新建、修改、完成、删除；针对现有项须用真实 ID。",
                TodoArgs,
                self.todo,
            )
        )
        self.register(
            Tool("calculator", "精确计算算术表达式，包括小数、括号和乘方。", CalcArgs, self.calc)
        )
        self.register(
            Tool(
                "search",
                "检索公开网页，返回标题、网址和摘要。只发送公开关键词。",
                SearchArgs,
                self.search,
                True,
            )
        )
        self.register(
            Tool(
                "weather",
                "查询城市今天起十天内某日的真实天气、温度及降水概率。",
                WeatherArgs,
                self.weather,
                True,
            )
        )
        self.register(
            Tool(
                "read_docs",
                "列出或读取用户挂载的本地文档。省略 path 列表，指定相对路径读取。",
                DocsArgs,
                self.docs,
            )
        )
        self.register(
            Tool(
                "memory_search",
                "回查本会话过去的事实和问答。可按主题、日期或日期范围查找。",
                RecallArgs,
                self.recall,
            )
        )
        self.register(
            Tool(
                "remember",
                "把用户明确要记住的事实、稳定偏好或重要纠正写入当前会话记忆。同主题会更新。",
                RememberArgs,
                self.remember,
            )
        )
        self.register(
            Tool("read_result", "按字符位置继续读取本会话已截断的工具输出。", PageArgs, self.page)
        )

    def register(self, tool: Tool):
        if tool.name in self.tools:
            raise ValueError("工具名称重复")
        self.tools[tool.name] = tool

    @property
    def schemas(self):
        return [t.schema() for t in self.tools.values()]

    def parse(self, name, raw):
        tool = self.tools.get(name)
        if not tool:
            raise ValueError("未注册的工具，请根据可用工具列表选择")
        return tool, parse_args(tool, raw)

    async def todo(self, s: Scope, a: TodoArgs):
        return change_todo(self.store, s.sid, a, s.rid)

    async def calc(self, s, a):
        return calculate(a.expression)

    async def search(self, s, a):
        return await search_web(self.http, a)

    async def weather(self, s, a):
        data = await forecast(self.http, a)
        with self.store.db:
            self.store.state(s.sid, city=data["city"], weather_day=data["day"])
        return data

    async def docs(self, s, a):
        data = await asyncio.to_thread(read_docs, self.settings.docs, a.path)
        if a.path:
            with self.store.db:
                self.store.state(s.sid, document=a.path)
        return data

    async def recall(self, s, a):
        if not a.query and not (a.start or a.end):
            raise ValueError("需要主题或日期")
        result = await self.memory.search(
            s.sid, a.query, a.start and a.start.isoformat(), a.end and a.end.isoformat()
        )
        self.store.event(s.rid, "recall", query=a.query, automatic=False, **result)
        return {
            "mode": result["mode"],
            "matches": [
                {k: h[k] for k in ("id", "label", "body", "kind", "created", "historical")}
                for h in result["hits"]
            ],
        }

    async def remember(self, s, a):
        if a.quote not in s.question:
            raise ValueError("只能保存这次用户输入中的原文，请核对 quote")
        return await self.memory.save(s.sid, s.rid, "fact", a.label, a.quote)

    async def page(self, s, a):
        record = self.store.read_artifact(s.sid, a.id)
        if record is None:
            raise ValueError("找不到这份工具结果")
        text = record["body"]
        if a.offset >= len(text):
            raise ValueError("偏移超出结果长度")
        page = text[a.offset : a.offset + 1050]
        return {
            "id": a.id,
            "content": page,
            "offset": a.offset,
            "total": len(text),
            "next_offset": a.offset + len(page) if a.offset + len(page) < len(text) else None,
        }

    def observation(self, scope, name, data):
        raw = pack(data)
        if len(raw) <= 1800 or name == "read_result":
            return data
        # For documents preserve plain text, so offsets refer to the original content.
        text = data["content"] if name == "read_docs" and "content" in data else raw
        ident = self.store.artifact(scope.rid, name, text)
        return {
            "artifact_id": ident,
            "preview": text[:1050],
            "total": len(text),
            "next_offset": 1050 if len(text) > 1050 else None,
            "tool": "read_result",
        }
