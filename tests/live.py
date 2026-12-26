"""Opt-in paid integration check. Only sends synthetic examples to the configured model."""

from __future__ import annotations

import argparse
import json
from uuid import uuid4

import httpx


def run(client):
    mine = []
    used = set()
    tokens = 0

    def api(method, path, **kwargs):
        res = client.request(method, "/api/" + path, **kwargs)
        res.raise_for_status()
        return res.json()

    def make(title):
        sid = api("POST", "sessions", json={"title": title})["id"]
        mine.append(sid)
        return "sessions/" + sid

    def chat(session, question, must=()):
        nonlocal tokens
        request = {"question": question, "request_id": uuid4().hex}
        rid = api("POST", session + "/runs", json=request)["id"]
        response = client.get("/api/runs/" + rid + "/events")
        response.raise_for_status()
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        assert events and events[-1]["kind"] == "end"
        last = events[-1]["body"]
        calls = [e["body"] for e in events if e["kind"] == "tool_end"]
        names = [x["name"] for x in calls if x["ok"]]
        used.update(names)
        for e in events:
            if e["kind"] == "model_end":
                tokens += e["body"]["usage"].get("total_tokens", 0)
        print(
            question[:34],
            "=>",
            [(x["name"], x.get("error", "ok")) for x in calls],
            last["status"],
            last["error"] or last["answer"][:155],
            flush=True,
        )
        assert last["status"] == "completed", last["error"]
        assert all(name in names for name in must), (names, must)
        state = api("GET", session)
        assert state["runs"][-1]["answer"] == last["answer"]
        assert api("POST", session + "/runs", json=request)["new"] is False
        return last["answer"], state, calls

    try:
        health = api("GET", "health")
        print("HEALTH", health, flush=True)
        assert health["configured"]
        a, b = make("验收 A"), make("验收 B")
        _, sa, _ = chat(
            a,
            "请实际查一下杭州明天的天气，再添加一条明早九点的待办“出门带伞”，无论是否下雨都添加。",
            ["weather", "todo"],
        )
        assert len(sa["todos"]) == 1 and sa["todos"][0]["title"] == "出门带伞"
        _, sb, _ = chat(
            b,
            "读一下本地《项目备忘.txt》，用计算器算出活动预算扣完场地和餐费后的余额。再建一条待办“提交海棠周报”。",
            ["read_docs", "calculator", "todo"],
        )
        assert len(sb["todos"]) == 1 and "1680" in sb["runs"][-1]["answer"].replace(",", "")
        _, sa2, _ = chat(a, "那后天呢？只查天气，不新增待办。", ["weather"])
        assert sa["session"]["state"]["weather_day"] != sa2["session"]["state"]["weather_day"]
        assert sa2["session"]["state"]["city"] == "杭州"
        _, sa3, _ = chat(a, "刚才那条待办时间改到同一天下午三点。", ["todo"])
        assert sa3["todos"][0]["id"] == sa["todos"][0]["id"]
        assert sa3["todos"][0]["due"].endswith("15:00")
        assert api("GET", b)["todos"] == sb["todos"]
        preference = "请记住我的回答偏好：答复一律先给结论，再解释。我的代号是青松七号。"
        _, sb2, _ = chat(b, preference, ["remember"])
        assert sb2["facts"]
        answer, _, _ = chat(b, "我的代号是什么，回答有什么要求？")
        assert "青松七号" in answer and "结论" in answer
        assert api("GET", a)["facts"] == []
        recall = api("POST", b + "/recall", json={"query": "回答习惯"})
        print(
            "RECALL",
            recall["mode"],
            [(x["bm25_rank"], x["vector_rank"]) for x in recall["hits"]],
            flush=True,
        )
        assert recall["hits"]
        check, _, _ = chat(
            b, "请明确调用 memory_search 核对历史记录里我的代号是什么。", ["memory_search"]
        )
        assert "青松七号" in check
        _, revised, _ = chat(
            b, "更正，之前的代号作废，请记住我的代号现在是紫杉三号。", ["remember"]
        )
        assert any("紫杉三号" in f["body"] for f in revised["facts"])
        check, _, _ = chat(b, "仅回答我现在的代号。")
        assert "紫杉三号" in check and "青松七号" not in check
        _, _, _ = chat(a, "请用 search 搜索 Python 官方网站，给出搜索结果中一个链接。", ["search"])
        print("PASS", sorted(used), "provider tokens", tokens, flush=True)
    finally:
        for sid in mine:
            client.delete("/api/sessions/" + sid)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8787")
    parser.add_argument("--paid", action="store_true", help="allow real LLM API requests")
    p = parser.parse_args()
    if not p.paid:
        parser.error("Provide --paid for the real model integration test")
    with httpx.Client(base_url=p.url, timeout=300, trust_env=False) as client:
        run(client)
