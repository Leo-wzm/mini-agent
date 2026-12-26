from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.memory import LocalEncoder, Memory
from backend.model import Call, Reply
from backend.runtime import Runtime
from backend.store import Store, pack, uid
from backend.tools import Registry


def calls(*specs):
    return Reply(calls=[Call(uid(), name, pack(data)) for name, data in specs])


class Script:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.inputs = []

    async def complete(self, messages, schemas, on_text):
        self.inputs.append(messages)
        assert {x["function"]["name"] for x in schemas} >= {
            "weather",
            "calculator",
            "read_docs",
            "todo",
            "search",
        }
        value = self.responses.pop(0) if self.responses else Reply("好的")
        if isinstance(value, Exception):
            raise value
        if callable(value):
            return await value(messages, on_text)
        if value.text:
            on_text(value.text)
        return value


@pytest.fixture
def cfg(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "样例.md").write_text("海棠项目：周五提交周报。")
    return Settings(
        data=tmp_path / "db", docs=docs, models=tmp_path / "missing", web=tmp_path / "web"
    )


@pytest.fixture
def store(cfg):
    source = Store(cfg.data)
    yield source
    source.db.close()


@pytest.fixture
def memory(store, cfg):
    return Memory(store, LocalEncoder(cfg.models))


@pytest.fixture
def client(cfg):
    with TestClient(create_app(cfg, model=Script())) as api:
        yield api


@pytest.fixture
def make_runtime(store, cfg, memory):
    def build(*replies, http=None, **settings):
        config = replace(cfg, **settings)
        model = Script(*replies)
        tools = Registry(config, store, memory, http)
        return Runtime(config, store, model, tools, memory)

    return build


async def dispatch(rt, sid, question="问题", token=None):
    row = rt.submit(sid, question, token or uid())
    if row["id"] in rt.tasks:
        await rt.tasks[row["id"]]
    return rt.store.history(sid, limit=1)[0]
