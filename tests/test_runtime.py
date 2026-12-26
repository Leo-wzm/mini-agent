import asyncio
import json

import httpx
import pytest

from backend.config import Settings
from backend.model import Call, ChatModel, ModelError, Reply, StreamParser
from backend.store import Store, pack, uid
from tests.conftest import calls, dispatch


@pytest.mark.asyncio
async def test_direct_and_follow_up(make_runtime, store):
    rt = make_runtime(Reply("答案一"), Reply("答案二"))
    sid = store.create("self")["id"]
    first = await dispatch(rt, sid, "初次问题")
    second = await dispatch(rt, sid, "然后呢")
    assert first["steps"] == 1 and second["steps"] == 1
    assert rt.model.inputs[-1][-2:] == [
        {"role": "assistant", "content": "答案一"},
        {"role": "user", "content": "然后呢"},
    ]
    assert [e["kind"] for e in store.events(first["id"])][-3:] == ["delta", "model_end", "end"]


@pytest.mark.asyncio
async def test_multiple_tools_to_answer(make_runtime, store):
    first = calls(("calculator", {"expression": "2*4", "purpose": "核对"}), ("read_docs", {}))
    rt = make_runtime(
        first,
        calls(("todo", {"action": "create", "title": "交作业"})),
        Reply("已完成", usage={"total_tokens": 53}),
    )
    sid = store.create("self")["id"]
    row = await dispatch(rt, sid)
    assert row["status"] == "completed" and row["steps"] == 3 and row["usage"]["total_tokens"] == 53
    assert [m["tool_call_id"] for m in rt.model.inputs[1][-2:]] == [c.id for c in first.calls]
    assert (
        len(store.todos(sid)) == 1
        and store.todos(sid)[0]["id"] in rt.model.inputs[-1][0]["content"]
    )
    assert [e["body"]["name"] for e in row["events"] if e["kind"] == "tool_end"] == [
        "calculator",
        "read_docs",
        "todo",
    ]


@pytest.mark.asyncio
async def test_bad_json_unknown_name_repair(make_runtime, store):
    rt = make_runtime(
        Reply(calls=[Call("a", "todo", "{oops"), Call("b", "unknown", "{}")]),
        calls(("calculator", {"expression": "42/0"})),
        calls(("calculator", {"expression": "42/6"})),
        Reply("7"),
    )
    sid = store.create("self")["id"]
    row = await dispatch(rt, sid)
    assert row["status"] == "completed"
    assert [e["body"]["ok"] for e in row["events"] if e["kind"] == "tool_end"] == [
        False,
        False,
        False,
        True,
    ]
    assert row["answer"] == "7"
    assert not store.todos(sid)


@pytest.mark.asyncio
async def test_loop_guard_and_request_dedup(make_runtime, store):
    create = calls(("todo", {"action": "create", "title": "一次就好"}))
    rt = make_runtime(create, create, create)
    sid = store.create("self")["id"]
    rid = rt.submit(sid, "new", "same-key")
    again = rt.submit(sid, "new", "same-key")
    assert rid["new"] and not again["new"] and rid["id"] == again["id"]
    with pytest.raises(ValueError):
        rt.submit(sid, "different", "same-key")
    await rt.tasks[rid["id"]]
    row = store.history(sid)[0]
    assert row["steps"] == 3 and row["status"] == "failed" and "重复" in row["error"]
    assert len(store.todos(sid)) == 1
    assert not rt.submit(sid, "new", "same-key")["new"]


@pytest.mark.asyncio
async def test_step_limit(make_runtime, store):
    rt = make_runtime(
        calls(("calculator", {"expression": "1"})),
        calls(("calculator", {"expression": "2"})),
        max_steps=2,
    )
    row = await dispatch(rt, store.create("self")["id"])
    assert row["status"] == "failed" and "2 步" in row["error"]


@pytest.mark.asyncio
async def test_timeout_retry_and_recovery(make_runtime, store):
    async def sleepy(req):
        await asyncio.sleep(2)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(sleepy)) as http:
        rt = make_runtime(
            ModelError("rate", True),
            calls(("weather", {"city": "杭州"})),
            Reply("暂时无法获取"),
            tool_timeout=0.02,
            http=http,
        )
        row = await dispatch(rt, store.create("self")["id"])
    assert row["status"] == "completed"
    assert [e["body"]["name"] for e in row["events"] if e["kind"] == "retry"] == [
        "model",
        "weather",
    ]
    assert "超时" in rt.model.inputs[-1][-1]["content"]


@pytest.mark.asyncio
async def test_interruption_after_first_token_not_replayed(make_runtime, store):
    async def disconnect(messages, send):
        send("前半句")
        raise ModelError("连接中断", True)

    rt = make_runtime(disconnect)
    row = await dispatch(rt, store.create("self")["id"])
    assert row["status"] == "failed" and len(rt.model.inputs) == 1 and row["answer"] == ""


@pytest.mark.asyncio
async def test_fifo_parallel_cancel_and_timeout(make_runtime, store):
    gate = asyncio.Event()
    began = asyncio.Event()

    async def wait(messages, send):
        began.set()
        await gate.wait()
        return Reply("done")

    rt = make_runtime(wait, Reply("B先完成"), Reply("排队完成"))
    a, b = [store.create("self")["id"] for _ in range(2)]
    first = rt.submit(a, "耗时", uid())["id"]
    await asyncio.wait_for(began.wait(), 1)
    queued = rt.submit(a, "排队", uid())["id"]
    skip = rt.submit(a, "取消排队", uid())["id"]
    other = await dispatch(rt, b, "独立")
    assert other["answer"] == "B先完成"
    assert store.one("SELECT status FROM runs WHERE id=?", queued)["status"] == "queued"
    assert rt.cancel(skip)
    assert rt.cancel(first)
    await asyncio.wait_for(rt.tasks[queued], 2)
    assert [row["status"] for row in store.history(a)] == ["cancelled", "completed", "cancelled"]
    assert not rt.busy(a)
    rt2 = make_runtime(wait, run_timeout=0.02)
    row = await dispatch(rt2, b)
    assert row["status"] == "failed" and "超时" in row["error"]


def test_restart_recovery(cfg):
    before = Store(cfg.data)
    sid = before.create("self")["id"]
    rid = before.enqueue(sid, "待执行", uid())[0]["id"]
    before.start(rid)
    before.enqueue(sid, "排队", uid())
    before.db.close()
    after = Store(cfg.data)
    assert all(row["status"] == "interrupted" for row in after.history(sid))
    assert after.events(rid)[-1]["kind"] == "end"
    after.db.close()


def frame(delta, reason=None):
    return "data: " + pack({"choices": [{"delta": delta, "finish_reason": reason}]})


def test_stream_parser_interleaved_fragments():
    p = StreamParser()
    p.receive(": keep-alive")
    assert not p.receive(frame({"reasoning_content": "private"}))
    p.receive(
        frame(
            {
                "tool_calls": [
                    {"index": 0, "id": "x", "function": {"name": "calcu", "arguments": '{"expr'}},
                    {
                        "index": 1,
                        "id": "y",
                        "function": {"name": "todo", "arguments": '{"action":'},
                    },
                ]
            }
        )
    )
    p.receive(
        frame(
            {
                "tool_calls": [
                    {"index": 1, "function": {"arguments": '"list"}'}},
                    {"index": 0, "function": {"name": "lator", "arguments": 'ession":"3+2"}'}},
                ]
            },
            "tool_calls",
        )
    )
    p.receive('data: {"choices":[],"usage":{"total_tokens":234}}')
    p.receive("data: [DONE]")
    result = p.finish()
    assert result.text == "" and result.usage == {"total_tokens": 234}
    assert [x.name for x in result.calls] == ["calculator", "todo"]
    assert [json.loads(x.arguments) for x in result.calls] == [
        {"expression": "3+2"},
        {"action": "list"},
    ]


@pytest.mark.parametrize("reason", [None, "length", "content_filter"])
def test_incomplete_generation_never_executes(reason):
    p = StreamParser()
    p.receive(
        frame(
            {
                "tool_calls": [
                    {"index": 0, "id": "a", "function": {"name": "todo", "arguments": "{}"}}
                ]
            },
            reason,
        )
    )
    with pytest.raises(ModelError):
        p.finish()


@pytest.mark.asyncio
async def test_auth_failure_sanitized():
    def reject(request):
        return httpx.Response(401, json={"error": {"message": "secret value do not expose"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        with pytest.raises(ModelError) as exc:
            await ChatModel(Settings(key="secret value"), client).complete([], [], lambda x: None)
        assert "secret" not in str(exc.value) and not exc.value.retry


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "stop"])
async def test_done_marker_alone_cannot_authorize_a_tool_call(make_runtime, store, reason):
    # A proxy can close SSE cleanly even when the model never finished its decision.
    async def ended_early(messages, send):
        p = StreamParser()
        p.receive(
            frame(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "first",
                            "function": {
                                "name": "todo",
                                "arguments": pack({"action": "create", "title": "不应写入"}),
                            },
                        }
                    ]
                }
            )
        )
        if reason:
            p.receive(frame({}, reason))
        p.receive("data: [DONE]")
        return p.finish()

    sid = store.create("owner")["id"]
    rt = make_runtime(ended_early, Reply("未执行写入"))
    row = await dispatch(rt, sid)
    assert store.todos(sid) == []
    assert not any(event["kind"] == "tool_start" for event in row["events"])


def test_plain_text_stream_with_terminal_marker_still_supported():
    p = StreamParser()
    p.receive(frame({"content": "正常纯文本"}))
    p.receive("data: [DONE]")
    assert p.finish().text == "正常纯文本"
