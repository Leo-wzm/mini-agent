"""200 synthetic rounds via the real harness and BGE, then a paid DeepSeek follow-up.

Run inside app via stdin. A temporary SQLite store keeps this separate from the user's data.
"""

import asyncio
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import httpx

from backend.config import Settings
from backend.memory import LocalEncoder, Memory
from backend.model import ChatModel, Reply
from backend.runtime import Runtime
from backend.store import Store, uid
from backend.tools import Registry


class FixtureModel:
    async def complete(self, messages, schemas, on_text):
        return Reply("已收到这条会议记录。")


async def exercise(config):
    store = Store(config.data)
    memory = Memory(store, LocalEncoder(config.models))
    assert memory.encoder.ready, "Install the model first"
    sid = store.create("temporary")["id"]
    async with httpx.AsyncClient(timeout=20) as http:
        tools = Registry(config, store, memory, http)
        rt = Runtime(config, store, FixtureModel(), tools, memory)

        async def send(text):
            rid = rt.submit(sid, text, uid())["id"]
            await rt.tasks[rid]
            row = store.history(sid, limit=1)[0]
            assert row["status"] == "completed", row["error"]
            return row

        await send("会议编号 ORCHID8866 的复核地点定在松风楼 307 室，联系人为林老师。")
        for i in range(2, 201):
            await send(f"第 {i} 份记录关注常规进度，例会内容要求更新产品测试清单。")
        assert not memory.facts(sid)
        assert "松风楼" not in store.session(sid)["summary"]
        assert store.one("SELECT count(*) AS n FROM memories WHERE vec IS NOT NULL")["n"] == 200
        print(
            "Synthetic turns: 200. Embeddings: 200. Original location absent from rolling summary and pinned facts.",
            flush=True,
        )
        rt.model = ChatModel(config, http)
        last = await send("请查一下会议编号 ORCHID8866 的复核地点和联系人，简短回复。")
        assert "林" in last["answer"] and "松风楼" in last["answer"] and "307" in last["answer"]
        stats = last["context"]
        assert 1 in stats["used_memory_ids"]
        print("PASS: live model answer", last["answer"])
        print(
            "Current window:",
            stats["turns"],
            "turns,",
            stats["estimated"],
            "estimated input tokens, checkpoint",
            stats["checkpoint"],
        )
        print("Automatic retrieval record IDs:", stats["used_memory_ids"], "Usage:", last["usage"])
        await rt.shutdown()
    store.db.close()


if __name__ == "__main__":
    if "--paid" not in sys.argv:
        raise SystemExit("This evaluation needs the --paid option")
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(exercise(replace(Settings.load(), data=Path(folder))))
