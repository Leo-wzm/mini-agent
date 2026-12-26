import json
import os
from pathlib import Path

import numpy as np
import pytest

from backend.config import now
from backend.memory import LocalEncoder, fuse
from backend.model import Reply
from backend.store import uid
from tests.conftest import calls, dispatch


def seed(store, sid, q="qa"):
    rid = store.enqueue(sid, q, uid())[0]["id"]
    store.end(rid, "completed", "done")
    return rid


@pytest.mark.asyncio
async def test_fts_when_encoder_not_installed(memory, store):
    a, b = [store.create("same")["id"] for _ in range(2)]
    for sid, text in ((a, "工业项目银河计划代号 KAPPA74211"), (b, "绝密 KAPPA74211")):
        await memory.save(sid, seed(store, sid), "episode", "代号", text)
    result = await memory.search(a, "kappa74211")
    assert result["mode"] == "bm25" and len(result["hits"]) == 1
    assert "工业项目" in result["hits"][0]["body"] and result["hits"][0]["bm25_rank"] == 1
    assert not (await memory.search(a, "不存在XYZ9000"))["hits"]
    assert not (await memory.search(a, "", "2000-01-01", "2000-01-02"))["hits"]
    assert len((await memory.search(a, "", now()[:10], now()[:10]))["hits"]) == 1
    with pytest.raises(ValueError):
        await memory.search(a, "x", "2027-02-01", "2027-01-01")
    await memory.search(a, '" - * () OR %;')
    assert not memory.encoder.ready


@pytest.mark.asyncio
async def test_consolidation_reject_stale_and_purge(memory, store):
    sid = store.create("same")["id"]
    first = seed(store, sid)
    second = seed(store, sid)

    async def put(rid, body):
        return await memory.save(sid, rid, "fact", "偏好", body)

    assert (await put(first, "先给代码"))["action"] == "saved"
    assert (await put(first, "先给代码"))["action"] == "unchanged"
    assert (await put(second, "只讲设计"))["action"] == "revised"
    assert (await put(first, "先给代码"))["action"] == "newer_exists"
    assert [f["body"] for f in memory.facts(sid)] == ["只讲设计"]
    assert not (await memory.search(sid, "代码"))["hits"]
    with store.db:
        store.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
    assert not store.all("SELECT * FROM memory_fts")
    assert not store.all("SELECT * FROM memories")


@pytest.mark.asyncio
async def test_quoted_only_fact_and_recall(make_runtime, store, memory):
    sid = store.create("x")["id"]
    rt = make_runtime(
        calls(("remember", {"label": "职业", "quote": "我是一名教师"})),
        calls(("remember", {"label": "职业", "quote": "我是一名医生"})),
        Reply("记下了"),
        calls(("memory_search", {"query": "医生"})),
        Reply("医生"),
    )
    await dispatch(rt, sid, "请记住我是一名医生。")
    assert not json.loads(rt.model.inputs[1][-1]["content"])["ok"]
    assert [f["body"] for f in memory.facts(sid)] == ["我是一名医生"]
    row = await dispatch(rt, sid, "我的工作是什么？")
    assert "医生" in rt.model.inputs[-1][-1]["content"]
    assert len([e for e in row["events"] if e["kind"] == "recall"]) == 2


def test_rrf_and_mmr():
    rows = [{"id": i, "body": str(i), "created": now()} for i in (1, 2, 3)]
    vec = {1: np.array([1.0, 0]), 2: np.array([1.0, 0]), 3: np.array([0.0, 1.0])}
    result = fuse(rows, [1, 2, 3], {1: 0.92, 2: 0.91, 3: 0.90}, vec)
    assert [r["id"] for r in result] == [1, 3, 2]
    assert result[0]["rrf"] == round(2 / 61, 6)


@pytest.mark.asyncio
async def test_actual_quantized_bge_synonyms(store, memory):
    path = Path(os.getenv("MODEL_DIR", "models"))
    if not (path / "model_quantized.onnx").exists():
        pytest.skip("Install local BGE weights to test real vector search")
    encoder = LocalEncoder(path)
    assert encoder.ready
    sid = store.create("x")["id"]
    info = [
        ("回答偏好", "答复一律先给结论，再解释"),
        ("饮食禁忌", "我吃花生会出现严重的过敏反应"),
        ("出行选择", "出差尽量坐高铁，不坐飞机"),
        ("编程语言", "我最喜欢用 Python 开发自动化脚本"),
        ("预算", "活动还有1680元"),
        ("昵称", "我的代号是青松七号"),
    ]
    for title, body in info:
        await memory.save(sid, seed(store, sid), "fact", title, body)
    assert not (await memory.search(sid, "还剩多少钱"))["hits"]
    memory.encoder = encoder
    await memory.rebuild()
    assert store.one("SELECT length(vec) AS n FROM memories LIMIT 1")["n"] == 512 * 4
    for question, expected in [
        ("回答习惯", "回答偏好"),
        ("我对哪种坚果过敏", "饮食禁忌"),
        ("商务旅行优先选什么交通工具", "出行选择"),
        ("写程序更爱用哪种语言", "编程语言"),
        ("还剩多少钱", "预算"),
        ("我的别名叫什么", "昵称"),
    ]:
        result = await memory.search(sid, question)
        assert result["mode"] == "hybrid"
        assert result["hits"] and result["hits"][0]["label"] == expected, (question, result)
        assert result["hits"][0]["vector_rank"] == 1
        if question == "还剩多少钱":
            assert result["hits"][0]["bm25_rank"] is None
    assert not (await memory.search(sid, "下周天气"))["hits"]


@pytest.mark.asyncio
async def test_two_hundred_turns_compaction_and_recall(make_runtime, store, memory):
    sid = store.create("user")["id"]
    rt = make_runtime(Reply("已登记"))
    await dispatch(rt, sid, "第一份报告的内部代号 ORCHID8866 用于复查")
    for i in range(2, 201):
        await dispatch(rt, sid, f"普通记录 {i}。")
    assert len(rt.model.inputs) == 200
    assert len(rt.model.inputs[-1]) == 22
    state = store.session(sid)
    assert state["compacted_until"] == 189 and state["summary"]
    assert "ORCHID8866" not in state["summary"]
    assert store.one("SELECT count(*) AS n FROM runs WHERE sid=?", sid)["n"] == 200
    assert store.one("SELECT count(*) AS n FROM memories WHERE sid=?", sid)["n"] == 200
    row = await dispatch(rt, sid, "帮我回查 ORCHID8866")
    assert "第一份报告" in rt.model.inputs[-1][0]["content"]
    assert row["context"]["used_memory_ids"] and row["context"]["dropped"] == 1
    assert row["context"]["estimated"] <= row["context"]["budget"]
    assert row["context"]["turns"] == 10


@pytest.mark.asyncio
async def test_pressure_compacts_without_splitting_tool_calls(make_runtime, store):
    sid = store.create("x")["id"]
    rt = make_runtime(
        Reply("对" * 980),
        Reply("嗯" * 950),
        calls(("calculator", {"expression": "34*4"})),
        Reply("136"),
        context_budget=6000,
    )
    await dispatch(rt, sid, "A" * 2000)
    await dispatch(rt, sid, "请继续" + "试" * 500)
    result = await dispatch(rt, sid, "还有吗")
    assert result["status"] == "completed"
    assert result["context"]["checkpoint"] > 0
    assert rt.model.inputs[-1][-2]["tool_calls"][0]["id"] == rt.model.inputs[-1][-1]["tool_call_id"]
    assert result["context"]["estimated"] <= 6000


@pytest.mark.asyncio
async def test_same_words_on_two_dates_preserve_both_episode_sources(store, memory):
    sid = store.create("user")["id"]
    days = ("2026-12-22", "2026-12-23")
    sources = []
    for day in days:
        rid = seed(store, sid, "今天签到")
        with store.db:
            store.db.execute("UPDATE runs SET created=? WHERE id=?", (day + "T08:00:00+08:00", rid))
        sources.append(rid)
        item = await memory.save(sid, rid, "episode", "今天签到", "用户：今天签到\n助手：已签到")
        repeated = await memory.save(
            sid, rid, "episode", "今天签到", "用户：今天签到\n助手：已签到"
        )
        assert repeated == {"id": item["id"], "action": "unchanged"}
    for day, rid in zip(days, sources):
        dated = await memory.search(sid, "", day, day)
        assert [hit["source"] for hit in dated["hits"]] == [rid]
        assert (await memory.search(sid, "签到", day, day))["hits"][0]["source"] == rid
