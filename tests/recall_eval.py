"""Small deterministic, hand-written illustration set. Not an external benchmark."""

import asyncio
import os
import tempfile
from pathlib import Path

from backend.memory import LocalEncoder, Memory
from backend.store import Store, uid

EXAMPLES = [
    ("回答偏好", "答复一律先给结论，再解释", "回答习惯"),
    ("饮食禁忌", "我吃花生会出现严重的过敏反应", "我对哪种坚果过敏"),
    ("出行选择", "出差尽量坐高铁，不坐飞机", "商务旅行优先选什么交通工具"),
    ("编程语言", "我最喜欢用 Python 开发自动化脚本", "写程序更爱用哪种语言"),
    ("预算", "活动还有1680元", "还剩多少钱"),
    ("昵称", "我的代号是青松七号", "我的别名叫什么"),
    ("工单", "发布问题跟进单 WX39285", "WX39285"),
    ("会议", "开会地点在3号会议室，议题是导航重构", "导航重构"),
]


async def evaluate(directory):
    store = Store(directory)
    sid = store.create("demo")["id"]
    memory = Memory(store, LocalEncoder(directory / "empty"))
    for name, doc, _ in EXAMPLES:
        rid = store.enqueue(sid, doc, uid())[0]["id"]
        store.end(rid, "completed", "好的")
        await memory.save(sid, rid, "fact", name, doc)
    score = {}
    for strategy in ("bm25", "hybrid"):
        if strategy == "hybrid":
            memory.encoder = LocalEncoder(Path(os.getenv("MODEL_DIR", "models")))
            if not memory.encoder.ready:
                raise RuntimeError("Use scripts/download_model.py before evaluation")
            await memory.rebuild()
        correct = 0
        for label, _, q in EXAMPLES:
            data = await memory.search(sid, q)
            first = data["hits"][0] if data["hits"] else {}
            correct += first.get("label") == label
            print(
                strategy,
                q,
                "=>",
                first.get("label", "-"),
                "expected",
                label,
                "lex",
                first.get("bm25_rank"),
                "vec",
                first.get("vector_rank"),
            )
        score[strategy] = f"{correct}/{len(EXAMPLES)}"
        negative = await memory.search(sid, "下周天气")
        print("negative query returned", len(negative["hits"]), "candidates")
    print("Top 1 in this demo set", score)
    store.db.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as path:
        asyncio.run(evaluate(Path(path)))
