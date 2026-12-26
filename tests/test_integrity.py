import json

import pytest

from backend.context import slim_current
from backend.model import Call, ModelError, Reply, StreamParser
from backend.store import pack
from tests.conftest import calls, dispatch
from tests.test_memory import seed


@pytest.mark.asyncio
async def test_preference_rewrite_during_tool_loop(store, memory, make_runtime):
    sid = store.create("same")["id"]
    old = seed(store, sid, "旧版约束")
    await memory.save(sid, old, "fact", "格式", "更喜欢代码块")
    await memory.save(sid, old, "episode", "格式", "用户说更喜欢代码块")
    snapshot = (await memory.search(sid, "代码块"))["hits"]
    assert len(snapshot) == 2
    rt = make_runtime(
        calls(("remember", {"label": "格式", "quote": "现在改成只讲原理"})), Reply("已更新")
    )
    await dispatch(rt, sid, "记住格式，现在改成只讲原理")
    assert memory.valid_hits(sid, snapshot) == []
    assert memory.facts(sid)[0]["body"] == "现在改成只讲原理"
    after = (await memory.search(sid, "代码块"))["hits"]
    assert after and all(h["kind"] == "episode" and h["historical"] for h in after)
    assert not memory.valid_hits(sid, after)


def test_compressed_observations_are_json_and_paired():
    def step(i):
        call = Call(str(i), "read_docs", "{}")
        return [
            {"role": "assistant", "content": None, "tool_calls": [call.message()]},
            {
                "role": "tool",
                "tool_call_id": call.id,
                "content": pack(
                    {
                        "ok": True,
                        "output": {
                            "artifact_id": "abc",
                            "preview": "数据" * 1000,
                            "next_offset": 1050,
                        },
                    }
                ),
            },
        ]

    groups = [step(i) for i in range(5)]
    retained, n, _ = slim_current(groups, 850)
    assert n > 0 and retained and len(retained) % 2 == 0
    for start, result in zip(retained[::2], retained[1::2]):
        assert start["tool_calls"][0]["id"] == result["tool_call_id"]
        data = json.loads(result["content"])
        assert data["ok"] and data["truncated"] and data["artifact_id"] == "abc"
    assert retained[-1]["tool_call_id"] == "4" and len(groups[0][1]["content"]) > 2000


@pytest.mark.asyncio
async def test_write_survives_later_provider_error(store, make_runtime):
    sid = store.create("A")["id"]
    rt = make_runtime(
        calls(("todo", {"action": "create", "title": "面试演练"})), ModelError("连接超时")
    )
    row = await dispatch(rt, sid, "增加面试演练")
    assert row["status"] == "failed" and len(store.todos(sid)) == 1
    assert store.session(sid)["state"]["last_todo_id"] == store.todos(sid)[0]["id"]
    assert any(
        e["kind"] == "tool_end" and e["body"]["output"]["action"] == "created"
        for e in row["events"]
    )
    assert not store.one("SELECT 1 FROM memories WHERE kind='episode' AND sid=?", sid)


@pytest.mark.asyncio
async def test_missing_embeddings_do_not_break_session(make_runtime, store, memory):
    sid = store.create("A")["id"]
    rt = make_runtime(Reply("可以"))
    row = await dispatch(rt, sid, "项目编号是 ZK39251")
    assert row["status"] == "completed"
    result = await memory.search(sid, "ZK39251")
    assert result["mode"] == "bm25" and result["hits"][0]["source"] == row["id"]


def test_artifact_route_denies_other_session(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    other = client.post("/api/sessions", json={}).json()["id"]
    store = client.app.state.runtime.store

    def prepare():
        return store.artifact(seed(store, sid), "read_docs", "abc sensitive")

    ident = client.portal.call(prepare)
    assert (
        client.get("/api/sessions/" + sid + "/artifacts/" + ident).json()["body"] == "abc sensitive"
    )
    assert client.get("/api/sessions/" + other + "/artifacts/" + ident).status_code == 404
    client.cookies.clear()
    assert client.get("/api/sessions/" + sid + "/artifacts/" + ident).status_code == 404


def test_duplicate_tool_id_responses_are_not_executed():
    p = StreamParser()
    p.receive(
        "data: "
        + pack(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": i,
                                    "id": "same",
                                    "function": {"name": "todo", "arguments": "{}"},
                                }
                                for i in range(2)
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        )
    )
    with pytest.raises(ModelError):
        p.finish()
