"""One paid task that has to follow the handle of an offloaded document."""

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from backend.config import Settings
from backend.memory import LocalEncoder, Memory
from backend.model import ChatModel
from backend.runtime import Runtime
from backend.store import Store, uid
from backend.tools import Registry


async def run(path):
    cfg = replace(Settings.load(), data=path / "db", docs=path / "docs")
    cfg.docs.mkdir()
    prefix = "前两节是验收样例的背景信息。\n" * 130
    (cfg.docs / "交接.md").write_text(
        prefix + "\n最终交付编号为 LANTERN-73816。\n", encoding="utf-8"
    )
    assert len(prefix) > 1800
    store = Store(cfg.data)
    memory = Memory(store, LocalEncoder(path / "offline"))
    sid = store.create("test")["id"]
    async with httpx.AsyncClient() as client:
        rt = Runtime(
            cfg, store, ChatModel(cfg, client), Registry(cfg, store, memory, client), memory
        )
        question = "读取《交接.md》，如有截断，请使用 read_result 继续读取，找出文末的最终交付编号。只回答编号。"
        rid = rt.submit(sid, question, uid())["id"]
        await rt.tasks[rid]
        row = store.history(sid)[0]
        tools = [e["body"] for e in row["events"] if e["kind"] == "tool_end" and e["body"]["ok"]]
        names = [t["name"] for t in tools]
        print(row["status"], row["answer"], row["error"], "tools", names)
        assert "read_docs" in names and "read_result" in names
        page = next(t["output"] for t in tools if "preview" in t["output"])
        assert "LANTERN" not in page["preview"] and "LANTERN-73816" in row["answer"]
        print(
            "PASS: first preview",
            len(page["preview"]),
            "of",
            page["total"],
            "characters, answer came from additional page.",
        )
        await rt.shutdown()
    store.db.close()


if __name__ == "__main__":
    if "--paid" not in sys.argv:
        raise SystemExit("Pass --paid to enable the live test")
    with TemporaryDirectory() as folder:
        asyncio.run(run(Path(folder)))
