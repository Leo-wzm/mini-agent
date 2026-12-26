import json
from datetime import date

import httpx
import pytest
from pydantic import ValidationError

from backend.actions import TodoArgs, calculate, change_todo, read_docs
from backend.model import Reply
from backend.network import SearchArgs, WeatherArgs, forecast, search_web
from backend.store import uid
from tests.conftest import calls, dispatch


@pytest.mark.parametrize(
    "exp,result",
    [
        ("0.1+0.2", "0.3"),
        ("5800-2200-48*40", "1680"),
        ("-(-3)**2", "-9"),
        ("9%4", "1"),
        ("-7//2", "-4"),
        ("7//-2", "-4"),
        ("-7%2", "1"),
        ("7%-2", "-1"),
        ("-6%2", "0"),
        ("-3.5%2", "0.5"),
        ("(5+1)/4", "1.5"),
        ("2**-2", "0.25"),
    ],
)
def test_arithmetic(exp, result):
    assert calculate(exp)["result"] == result


@pytest.mark.parametrize(
    "exp",
    [
        "1/0",
        "open('x')",
        "2**9999",
        "2**2**10",
        "__import__('os')",
        "2" * 120,
        "3[0]",
        "n+2",
        "nan",
        "(",
        "2<<100000",
        "0**-1",
    ],
)
def test_unsafe_and_invalid(exp):
    with pytest.raises(ValueError):
        calculate(exp)


def test_documents_allowed_only(cfg, tmp_path):
    (tmp_path / "secret.txt").write_text("SECRET")
    (cfg.docs / ".env.txt").write_text("SECRET")
    (cfg.docs / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert read_docs(cfg.docs, None) == {"documents": ["样例.md"]}
    assert "海棠" in read_docs(cfg.docs, "样例.md")["content"]
    for path in ("../secret.txt", "/etc/passwd", "link.txt", ".env.txt", "notfound"):
        with pytest.raises(ValueError):
            read_docs(cfg.docs, path)


def test_schema_and_registration(make_runtime):
    tools = make_runtime().tools
    assert len(tools.schemas) >= 5
    for schema in tools.schemas:
        fn = schema["function"]
        assert fn["description"] and fn["parameters"]["additionalProperties"] is False
        assert "sid" not in fn["parameters"]["properties"]
    with pytest.raises(ValueError):
        tools.register(tools.tools["todo"])
    for name, args in (
        ("nope", "{}"),
        ("calculator", "{"),
        ("todo", '{"action":"list","sid":"other"}'),
    ):
        with pytest.raises(ValueError):
            tools.parse(name, args)


@pytest.mark.parametrize(
    "data",
    [
        {"action": "create", "title": " "},
        {"action": "create", "title": "a", "due": "2025-02-29"},
        {"action": "delete"},
        {"action": "update", "id": "abcdabcd"},
        {"action": "other"},
        {"action": "complete", "id": "0"},
        {"action": "list", "other": True},
    ],
)
def test_todo_validation(data):
    with pytest.raises(ValidationError):
        TodoArgs(**data)


def test_todo_scope_and_receipt(store):
    a, b = (store.create("user")["id"] for _ in range(2))
    rid = store.enqueue(a, "one", uid())[0]["id"]

    def call(sid, **kwargs):
        return change_todo(store, sid, TodoArgs(**kwargs), rid if sid == a else None)

    todo = call(a, action="create", title="周报", due="2027-01-01T09:00")["item"]
    assert call(a, action="create", title="周报", due="2027-01-01 09:00", purpose="重试")[
        "replayed"
    ]
    assert len(store.todos(a)) == 1 and store.todos(b) == []
    with pytest.raises(ValueError):
        call(b, action="delete", id=todo["id"])
    assert call(a, action="complete", id=todo["id"])["item"]["done"]
    row = call(a, action="update", id=todo["id"], done=False, due=None, title="补周报")["item"]
    assert row["due"] is None and not row["done"] and row["title"] == "补周报"
    assert store.session(a)["state"]["last_todo_id"] == todo["id"]
    call(a, action="delete", id=todo["id"])
    assert store.todos(a) == [] and store.session(a)["state"]["last_todo_id"] is None


@pytest.mark.asyncio
async def test_weather_and_followup(make_runtime, store):
    def transport(request):
        if request.url.host.startswith("geocoding"):
            assert request.url.params["name"] == "杭州"
            return httpx.Response(
                200, json={"results": [{"latitude": 30, "longitude": 120, "name": "杭州"}]}
            )
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": ["2027-01-01", "2027-01-02"],
                    "weather_code": [0, 61],
                    "temperature_2m_min": [1, 3],
                    "temperature_2m_max": [8, 10],
                    "precipitation_probability_max": [0, 80],
                },
                "current": {"temperature_2m": 5, "weather_code": 0},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        rt = make_runtime(
            calls(("weather", {"city": "杭州市"})),
            Reply("晴"),
            calls(("weather", {"city": "杭州", "day": "2027-01-02"})),
            Reply("雨"),
            http=http,
        )
        sid = store.create("x")["id"]
        await dispatch(rt, sid, "杭州今天天气")
        row = await dispatch(rt, sid, "明天呢？")
        assert row["answer"] == "雨" and store.session(sid)["state"]["weather_day"] == "2027-01-02"
        assert "杭州" in rt.model.inputs[2][0]["content"]
        assert "2027-01-01" in rt.model.inputs[2][0]["content"]
        assert (
            json.loads(rt.model.inputs[-1][-1]["content"])["output"]["rain_probability_percent"]
            == 80
        )
        with pytest.raises(ValueError):
            await forecast(http, WeatherArgs(city="杭州", day=date(2027, 3, 1)))


@pytest.mark.asyncio
async def test_search_rss_and_fallback():
    feed = """<rss><channel><item><title>Python</title><link>https://python.org/</link>
          <description>Public site</description></item><item><link>javascript:alert(1)</link></item></channel></rss>"""
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=feed))
    ) as http:
        data = await search_web(http, SearchArgs(query="python"))
        assert len(data["results"]) == 1 and data["source"] == "Bing RSS"

    def backup(request):
        if "bing" in request.url.host:
            return httpx.Response(503)
        return httpx.Response(
            200, json=["x", ["Python"], ["Language"], ["https://zh.wikipedia.org/wiki/Python"]]
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(backup)) as http:
        data = await search_web(http, SearchArgs(query="Python"))
        assert "维基" in data["source"]


@pytest.mark.asyncio
async def test_offload_paging_and_isolation(cfg, store, make_runtime):
    (cfg.docs / "大文档.md").write_text("甲" * 1050 + "正确位置" * 400)
    a, b = (store.create("user")["id"] for _ in range(2))
    rt = make_runtime(calls(("read_docs", {"path": "大文档.md"})), Reply("结果"))
    await dispatch(rt, a)
    view = json.loads(rt.model.inputs[-1][-1]["content"])["output"]
    assert view["next_offset"] == 1050 and len(view["preview"]) == 1050
    key = view["artifact_id"]
    assert store.read_artifact(b, key) is None
    assert "正确位置" in store.read_artifact(a, key)["body"]
    rt.model.responses = [calls(("read_result", {"id": key, "offset": 1050})), Reply("ok")]
    await dispatch(rt, a)
    assert "正确位置" in rt.model.inputs[-1][-1]["content"]


def test_create_done_is_persisted_and_used_by_the_receipt(store):
    sid = store.create("user")["id"]
    rid = store.enqueue(sid, "记录两次签到", uid())[0]["id"]

    def create(**kw):
        return change_todo(store, sid, TodoArgs(action="create", title="签到", **kw), rid)

    completed = create(done=True)
    assert completed["item"]["done"] is True
    assert create(done=True)["replayed"]
    pending = create()
    assert pending["item"]["done"] is False
    assert create(done=False)["replayed"]
    assert completed["item"]["id"] != pending["item"]["id"]
    assert [row["done"] for row in store.todos(sid)] == [False, True]
