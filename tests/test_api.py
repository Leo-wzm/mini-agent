import json

from backend.config import Settings, read_secret
from backend.store import uid


def create(client, title="新对话"):
    response = client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    return "/api/sessions/" + response.json()["id"]


def post(client, sid, question):
    response = client.post(sid + "/runs", json={"request_id": uid(), "question": question})
    assert response.status_code == 202
    return "/api/runs/" + response.json()["id"]


def frames(client, rid, headers=None):
    response = client.get(rid + "/events", headers=headers)
    assert response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(x[6:]) for x in response.text.splitlines() if x.startswith("data: ")]


def test_session_crud_followup_and_reconnect(client):
    sid = create(client)
    rid = post(client, sid, "你好")
    events = frames(client, rid)
    assert [e["kind"] for e in events] == [
        "queued",
        "running",
        "recall",
        "model_start",
        "delta",
        "model_end",
        "end",
    ]
    assert frames(client, rid, {"Last-Event-ID": str(events[-3]["seq"])}) == events[-2:]
    assert events[-1]["body"]["answer"] == "好的"
    assert client.get(sid).json()["session"]["title"] == "你好"
    assert client.patch(sid, json={"title": "我的学习"}).json()["title"] == "我的学习"
    assert client.get("/api/sessions").json()[0]["title"] == "我的学习"
    assert client.delete(sid).status_code == 200
    assert client.get(sid).status_code == 404
    assert client.get(rid + "/events").status_code == 404


def test_browser_identity_and_same_browser_different_session(client):
    a, b = create(client, "A"), create(client, "B")
    todo = client.post(a + "/todos", json={"action": "create", "title": "A的独立待办"}).json()[
        "item"
    ]
    rid = post(client, a, "仅A可见的项目代号 ACES8888")
    frames(client, rid)
    assert client.get(b).json()["todos"] == []
    assert (
        client.post(b + "/todos", json={"action": "complete", "id": todo["id"]}).status_code == 422
    )
    assert not client.post(b + "/recall", json={"query": "ACES8888"}).json()["hits"]
    assert client.post(a + "/recall", json={"query": "ACES8888"}).json()["hits"]
    client.cookies.clear()
    assert client.get("/api/sessions").json() == []
    for method, path in (
        ("GET", a),
        ("PATCH", a),
        ("DELETE", a),
        ("POST", a + "/todos"),
        ("POST", a + "/runs"),
        ("POST", a + "/recall"),
        ("GET", rid + "/events"),
        ("POST", rid + "/cancel"),
        ("GET", a + "/artifacts/abc"),
    ):
        res = client.request(
            method,
            path,
            json={"action": "list"}
            if path.endswith("/todos")
            else {"question": "hello"}
            if path.endswith("/runs")
            else {},
        )
        assert res.status_code == 404, (method, path, res.text)


def test_input_validation_csrf(client):
    sid = create(client)
    assert client.post(sid + "/runs", json={"question": "    "}).status_code == 422
    assert client.post(sid + "/runs", json={"question": "a" * 4001}).status_code == 422
    assert (
        client.post(
            sid + "/todos",
            json={"action": "create", "title": "demo"},
            headers={"origin": "https://bad.invalid"},
        ).status_code
        == 403
    )
    assert client.get("/api/health", headers={"host": "bad.invalid"}).status_code == 400
    assert client.post(sid + "/recall", json={"query": ""}).status_code == 422
    assert client.get(sid).headers["cache-control"] == "no-store"


def test_history_paging(client):
    sid = create(client)
    for i in range(32):
        frames(client, post(client, sid, "消息" + str(i)))
    data = client.get(sid).json()
    assert data["more"] and len(data["runs"]) == 30
    prior = client.get(sid, params={"before": data["runs"][0]["seq"]}).json()
    assert len(prior["runs"]) == 2 and not prior["more"]
    assert prior["runs"][-1]["seq"] < data["runs"][0]["seq"]


def test_secret_file_is_not_forwarded_to_custom_host(tmp_path, monkeypatch):
    key = "sk-" + "x" * 30
    path = tmp_path / "file.txt"
    path.write_text("comment\n" + key + "\nsk-" + "y" * 30, encoding="utf-8-sig")
    assert read_secret(str(path)) == key
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_KEY_FILE", str(path))
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    assert Settings.load().key == key and key not in repr(Settings.load())
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com.invalid")
    assert not Settings.load().key
