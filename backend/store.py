"""All SQL writes run on the single API event loop. No transaction spans an await."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from .config import now


def uid() -> str:
    return uuid4().hex


def pack(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(directory / "agent.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(Path(__file__).with_name("schema.sql").read_text("utf-8"))
        # An in-flight external action must never be blindly replayed after a crash.
        for run in self.all("SELECT id FROM runs WHERE status IN ('running','queued')"):
            self.end(
                run["id"], "interrupted", error="服务已重启。请核对已保存的待办与执行记录，再继续。"
            )

    def all(self, sql, *args):
        return [dict(row) for row in self.db.execute(sql, args)]

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    def sessions(self, owner):
        return self.all(
            """SELECT id,title,created,updated,EXISTS(
            SELECT 1 FROM runs WHERE runs.sid=sessions.id AND status IN ('running','queued')
        ) AS busy FROM sessions WHERE owner=? ORDER BY updated DESC,rowid DESC""",
            owner,
        )

    def create(self, owner, title="新对话"):
        sid, ts = uid(), now()
        with self.db:
            self.db.execute(
                "INSERT INTO sessions(id,owner,title,created,updated) VALUES(?,?,?,?,?)",
                (sid, owner, title, ts, ts),
            )
        return self.session(sid)

    def session(self, sid):
        row = self.one("SELECT * FROM sessions WHERE id=?", sid)
        if row:
            row["state"] = json.loads(row["state"])
            row.pop("owner")
        return row

    def state(self, sid, **patch):
        data = self.session(sid)["state"]
        data.update(patch)
        self.db.execute(
            "UPDATE sessions SET state=?,updated=? WHERE id=?", (pack(data), now(), sid)
        )

    def event(self, rid, kind, **body):
        with self.db:
            return self.db.execute(
                "INSERT INTO events(run,kind,body,at) VALUES(?,?,?,?)",
                (rid, kind, pack(body), now()),
            ).lastrowid

    def events(self, rid, after=0, *, trace=False):
        where = " AND kind NOT IN ('delta','end')" if trace else ""
        rows = self.all(
            f"SELECT * FROM events WHERE run=? AND seq>?{where} ORDER BY seq", rid, after
        )
        return [{**r, "body": json.loads(r["body"])} for r in rows]

    def enqueue(self, sid, question, request_id):
        row = self.one("SELECT * FROM runs WHERE sid=? AND request_id=?", sid, request_id)
        if row:
            if row["question"] != question:
                raise ValueError("同一请求号不能用于另一条消息")
            return row, False
        rid, ts = uid(), now()
        with self.db:
            self.db.execute(
                """INSERT INTO runs(id,sid,request_id,question,status,created)
                             VALUES(?,?,?,?,'queued',?)""",
                (rid, sid, request_id, question, ts),
            )
            self.db.execute(
                """UPDATE sessions SET updated=?,
                title=CASE WHEN title='新对话' THEN ? ELSE title END WHERE id=?""",
                (ts, clip(" ".join(question.split()), 26), sid),
            )
        self.event(rid, "queued")
        return self.one("SELECT * FROM runs WHERE id=?", rid), True

    def start(self, rid):
        with self.db:
            self.db.execute("UPDATE runs SET status='running' WHERE id=?", (rid,))
        self.event(rid, "running")

    def tick(self, rid, steps, context, usage):
        with self.db:
            self.db.execute(
                "UPDATE runs SET steps=?,context=?,usage=? WHERE id=?",
                (steps, pack(context), pack(usage), rid),
            )

    def end(self, rid, status, answer="", error=None, usage=None):
        ts = now()
        with self.db:
            self.db.execute(
                """UPDATE runs SET status=?,answer=?,error=?,finished=?,usage=coalesce(?,usage)
                            WHERE id=?""",
                (status, answer, error, ts, pack(usage) if usage else None, rid),
            )
            self.db.execute(
                "UPDATE sessions SET updated=? WHERE id=(SELECT sid FROM runs WHERE id=?)",
                (ts, rid),
            )
            self.db.execute(
                "INSERT INTO events(run,kind,body,at) VALUES(?,?,?,?)",
                (rid, "end", pack({"status": status, "answer": answer, "error": error}), ts),
            )

    def history(self, sid, before=None, limit=40):
        rows = self.all(
            """SELECT id,seq,sid,question,answer,status,error,created,finished,steps,usage,context
            FROM runs WHERE sid=? AND seq<? ORDER BY seq DESC LIMIT ?""",
            sid,
            before or 2**62,
            limit,
        )
        for r in rows:
            for key in ("usage", "context"):
                r[key] = json.loads(r[key])
            r["events"] = self.events(r["id"], trace=True)
        return rows[::-1]

    def todos(self, sid):
        rows = self.all(
            "SELECT * FROM todos WHERE sid=? ORDER BY done, created DESC,rowid DESC", sid
        )
        return [{**item, "done": bool(item["done"])} for item in rows]

    def artifact(self, rid, tool, body):
        ident = uid()[:16]
        with self.db:
            self.db.execute("INSERT INTO artifacts VALUES(?,?,?,?)", (ident, rid, tool, body))
        return ident

    def read_artifact(self, sid, ident):
        return self.one(
            """SELECT tool,body FROM artifacts JOIN runs ON runs.id=artifacts.run
                        WHERE sid=? AND artifacts.id=?""",
            sid,
            ident,
        )
