"""Persist a private test conversation across an explicitly requested Docker service restart."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import subprocess
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def run(url, rebuild):
    if url.split(":")[1] not in ("//127.0.0.1", "//localhost"):
        raise ValueError("Use a loopback URL only")
    browser = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(path, method="GET", data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(
            url + "/api/" + path,
            data=body,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with browser.open(req, timeout=100) as r:
            if path.endswith("/events"):
                return [
                    json.loads(line[6:])
                    for line in r.read().decode().splitlines()
                    if line.startswith("data: ")
                ]
            return json.load(r)

    def compose(*args):
        subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True)

    def ready():
        for _ in range(50):
            try:
                if request("health")["ok"]:
                    return
            except (URLError, ConnectionError, TimeoutError):
                pass
            time.sleep(1)
        raise RuntimeError("App did not become healthy")

    def start(text):
        request_id = uuid4().hex
        result = request(path + "/runs", "POST", {"question": text, "request_id": request_id})
        frames = request("runs/" + result["id"] + "/events")
        assert frames[-1]["body"]["status"] == "completed", frames[-1]["body"]["error"]
        return frames[-1]["body"]["answer"]

    def idle():
        compose(
            "exec",
            "-T",
            "app",
            "python",
            "-c",
            """import sqlite3; db=sqlite3.connect('file:/data/agent.sqlite3?mode=ro',uri=True); count=db.execute("SELECT count(*) FROM runs WHERE status IN ('running','queued')").fetchone()[0]; assert count==0, 'Busy: postpone restart'""",
        )

    ready()
    idle()
    path = "sessions/" + request("sessions", "POST", {"title": "重启验收"})["id"]
    try:
        start("请记住我的内部代号是星河9638。并新建一条待办“核对重启结果”。")
        initial = request(path)
        assert len(initial["todos"]) == 1 and initial["facts"] and initial["runs"][0]["events"]
        rid = initial["runs"][0]["id"]
        event_path = "runs/" + rid + "/events"
        original_events = request(event_path)
        print(
            "Before", len(initial["runs"]), "turns,", len(original_events), "SSE events", flush=True
        )
        idle()
        if rebuild:
            compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "app")
        else:
            compose("restart", "app")
        ready()
        reopened = request(path)
        recovered_events = request(event_path)
        assert recovered_events == original_events, "original SSE event log changed"
        print(
            "After",
            len(reopened["runs"]),
            "turns,",
            len(recovered_events),
            "SSE events",
            flush=True,
        )
        for field in ["todos", "runs", "facts", "session", "memory_count"]:
            if field == "runs" and initial[field] != reopened[field]:
                for a, b in zip(initial[field], reopened[field]):
                    print("Changed run fields:", [k for k in a if a[k] != b.get(k)])
            assert initial[field] == reopened[field], field
        result = request(path + "/recall", "POST", {"query": "星河9638"})
        assert result["hits"] and result["mode"] == "hybrid"
        answer = start("我的代号是什么？刚才的待办是什么？请简短回答。")
        assert "星河9638" in answer and "核对重启结果" in answer
        print(
            "PASS: session, transcript, trace, todos, facts and hybrid index persisted. Follow-up passed."
        )
    finally:
        request(path, "DELETE")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8787")
    p.add_argument(
        "--paid-restart",
        action="store_true",
        help="send two synthetic messages and restart project app",
    )
    p.add_argument(
        "--recreate", action="store_true", help="recreate app from already-built image instead"
    )
    args = p.parse_args()
    if not args.paid_restart:
        p.error("Local restart with paid model requests needs --paid-restart")
    run(args.url, args.recreate)
