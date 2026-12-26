"""Session-scoped recall. SQLite is the source of truth, vectors are replaceable."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

import jieba
import numpy as np

from .config import ZONE
from .store import Store, clip, pack

log = logging.getLogger(__name__)
jieba.setLogLevel(logging.ERROR)

FILES = {
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}
STOP = set(
    "我 的 有 过 了 在 你 他 这 那 吗 是 和 也 还 之前 说 什么 怎么 哪个 帮 想 要 不 请".split()
)


def terms(text: str) -> list[str]:
    words = jieba.cut_for_search(text.casefold())
    return [x for x in words if x not in STOP and re.fullmatch(r"[\w]+", x)]


class LocalEncoder:
    """Pinned, quantized BGE. Never downloads anything during a request."""

    def __init__(self, path: Path):
        self.ready = False
        self.failure = "模型未安装"
        self._lock = threading.Lock()
        try:
            for file, expected in FILES.items():
                if not (path / file).is_file():
                    return
                if hashlib.sha256((path / file).read_bytes()).hexdigest() != expected:
                    self.failure = "模型文件校验失败"
                    return
            import onnxruntime as ort
            from tokenizers import Tokenizer

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            self.model = ort.InferenceSession(
                str(path / "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"]
            )
            self.tok = Tokenizer.from_file(str(path / "tokenizer.json"))
            self.tok.enable_truncation(max_length=512)
            self.tok.enable_padding()
            self.ready = True
            self.failure = ""
        except Exception as exc:
            self.failure = "模型初始化失败"
            log.warning("BGE unavailable (%s), fallback to FTS5", type(exc).__name__)

    def encode(self, texts: list[str]) -> list[np.ndarray]:
        if not self.ready or not texts:
            return []
        try:
            with self._lock:
                batch = self.tok.encode_batch(texts)
                inputs = {
                    "input_ids": [t.ids for t in batch],
                    "attention_mask": [t.attention_mask for t in batch],
                    "token_type_ids": [t.type_ids for t in batch],
                }
                feed = {
                    i.name: np.asarray(inputs[i.name], np.int64) for i in self.model.get_inputs()
                }
                out = self.model.run(None, feed)[0]
                vec = out[:, 0, :] if out.ndim == 3 else out
                vec = vec.astype(np.float32)
                vec /= np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9)
                return list(vec)
        except Exception as exc:
            self.ready = False
            self.failure = "向量生成失败"
            log.warning("BGE error (%s), fallback to FTS5", type(exc).__name__)
            return []


def diversity(a, b, vectors):
    if a["id"] in vectors and b["id"] in vectors:
        return max(0, float(vectors[a["id"]] @ vectors[b["id"]]))
    x, y = set(a["body"]), set(b["body"])
    return len(x & y) / max(1, len(x | y))


def fuse(rows, lex, sim, vectors, limit=5):
    """Each retriever votes by rank. Time only breaks close matches. MMR reduces redundancy."""
    floor = max(0.44, max(sim.values(), default=0) - 0.085)
    semantic = sorted((i for i in sim if sim[i] >= floor), key=lambda i: (-sim[i], -i))[:10]
    ranks = [{k: j for j, k in enumerate(order, 1)} for order in (lex[:10], semantic)]
    pool = []
    for row in rows:
        i = row["id"]
        if not any(i in rank for rank in ranks):
            continue
        rrf = sum(1 / (60 + rank[i]) for rank in ranks if i in rank)
        days = max(0, (datetime.now(ZONE) - datetime.fromisoformat(row["created"])).days)
        score = rrf * 30.5 * (0.94 + 0.06 / (1 + days / 30))
        pool.append(
            {
                **row,
                "bm25_rank": ranks[0].get(i),
                "vector_rank": ranks[1].get(i),
                "similarity": round(sim[i], 4) if i in sim else None,
                "rrf": round(rrf, 6),
                "relevance": round(score, 5),
            }
        )
    result = []
    while pool and len(result) < limit:
        for v in pool:
            duplicate = max((diversity(v, prev, vectors) for prev in result), default=0)
            v["mmr"] = round(0.72 * v["relevance"] - 0.28 * duplicate, 5)
        best = max(pool, key=lambda x: (x["mmr"], x["id"]))
        pool.remove(best)
        if best["mmr"] > 0 or not result:
            result.append(best)
    return result


class Memory:
    def __init__(self, store: Store, encoder):
        self.store = store
        self.encoder = encoder

    async def save(self, sid, rid, kind, label, body):
        body = clip(body.strip(), 450)
        label = clip(label.strip(), 48)
        if not body or not label:
            raise ValueError("记忆内容与主题均不能为空")
        # A fact supersedes a topic. An episode belongs to one concrete turn,
        # even when two turns on different days have identical text.
        if kind == "episode":
            prior = self.store.one(
                "SELECT id,body FROM memories WHERE sid=? AND source=? AND kind='episode' AND active=1",
                sid,
                rid,
            )
        else:
            prior = self.store.one(
                "SELECT id,body,source FROM memories WHERE sid=? AND label=? AND kind='fact' AND active=1",
                sid,
                label,
            )
        if prior and prior["body"] == body:
            return {"id": prior["id"], "action": "unchanged"}
        text = f"{label} {body}"
        vectors = await asyncio.to_thread(self.encoder.encode, [text])
        words = " ".join(terms(text))
        source = self.store.one("SELECT seq,created FROM runs WHERE sid=? AND id=?", sid, rid)
        if not source:
            raise ValueError("会话来源不匹配")
        with self.store.db as db:
            if kind == "fact" and prior:
                # Compression must not overwrite a fact from a newer turn.
                if (
                    self.store.one("SELECT seq FROM runs WHERE id=?", prior["source"])["seq"]
                    > source["seq"]
                ):
                    return {"id": prior["id"], "action": "newer_exists"}
                db.execute("UPDATE memories SET active=0 WHERE id=?", (prior["id"],))
                db.execute("DELETE FROM memory_fts WHERE rowid=?", (prior["id"],))
            key = db.execute(
                """INSERT INTO memories(sid,source,kind,label,body,created,vec)
               VALUES(?,?,?,?,?,?,?)""",
                (
                    sid,
                    rid,
                    kind,
                    label,
                    body,
                    source["created"],
                    vectors[0].tobytes() if vectors else None,
                ),
            ).lastrowid
            db.execute("INSERT INTO memory_fts(rowid,words,scope) VALUES(?,?,?)", (key, words, sid))
        return {"id": key, "action": "revised" if kind == "fact" and prior else "saved"}

    def facts(self, sid, limit=8):
        return self.store.all(
            """SELECT id,label,body,created FROM memories
           WHERE active=1 AND sid=? AND kind='fact' ORDER BY created DESC,id DESC LIMIT ?""",
            sid,
            limit,
        )

    async def rebuild(self):
        """Rebuild missing indexes after installing the optional local model."""
        while self.encoder.ready:
            rows = self.store.all(
                "SELECT id,label,body FROM memories WHERE vec IS NULL AND active=1 LIMIT 8"
            )
            if not rows:
                break
            vectors = await asyncio.to_thread(
                self.encoder.encode, [r["label"] + " " + r["body"] for r in rows]
            )
            if not vectors:
                break
            with self.store.db as db:
                db.executemany(
                    "UPDATE memories SET vec=? WHERE id=? AND active=1",
                    [(v.tobytes(), r["id"]) for v, r in zip(vectors, rows)],
                )
            await asyncio.sleep(0.05)

    async def search(self, sid, query, start=None, end=None, limit=5):
        if start and end and start > end:
            raise ValueError("开始日期不能晚于结束日期")
        clause = "m.sid=? AND m.active=1"
        args = [sid]
        for op, dt in ((">=", start), ("<=", end)):
            if dt:
                clause += f" AND substr(m.created,1,10){op}?"
                args.append(dt)
        rows = self.store.all(
            f"""SELECT m.id,m.label,m.body,m.kind,m.source,m.created,m.vec,
               EXISTS (SELECT 1 FROM memories prior WHERE prior.source=m.source
                AND prior.sid=m.sid AND prior.kind='fact' AND prior.active=0 AND m.kind='episode')
                AS historical
            FROM memories m WHERE {clause} ORDER BY m.created DESC,m.id DESC""",
            *args,
        )
        vectors = {r["id"]: np.frombuffer(r["vec"], dtype=np.float32) for r in rows if r["vec"]}
        for r in rows:
            r.pop("vec")
            r["historical"] = bool(r["historical"])
        if not query.strip() and (start or end):
            return {"mode": "date", "total": len(rows), "hits": rows[:limit]}
        toks = list(dict.fromkeys(terms(query)))[:32]
        found = []
        if toks:
            expr = " OR ".join('"' + t + '"' for t in toks)
            found = self.store.all(
                f"""SELECT m.id FROM memory_fts JOIN memories m ON m.id=memory_fts.rowid
                  WHERE memory_fts MATCH ? AND {clause} ORDER BY bm25(memory_fts), m.id DESC LIMIT 10""",
                expr,
                *args,
            )
        sim = {}
        if vectors and self.encoder.ready:
            encoded = await asyncio.to_thread(
                self.encoder.encode, [query, "为这个句子生成表示以用于检索相关文章：" + query]
            )
            if encoded:
                # Blend bare and instruction-prefixed queries, especially for short Chinese subjects.
                q = 0.65 * encoded[0] + 0.35 * encoded[1]
                sim = {i: float(v @ q) for i, v in vectors.items() if len(v) == len(q)}
        rankable = (
            sim
            if len(query.strip()) >= 3
            else {r["id"]: sim[r["id"]] for r in found if r["id"] in sim}
        )
        hits = fuse(rows, [r["id"] for r in found], rankable, vectors, limit)
        mode = "hybrid" if sim or (not rows and self.encoder.ready) else "bm25"
        return {"mode": mode, "total": len(rows), "hits": hits}

    def valid_hits(self, sid, hits):
        """A tool may have revised a fact since automatic recall earlier in this run."""
        if not hits:
            return []
        live = self.store.all(
            """SELECT id FROM memories m WHERE m.sid=? AND m.active=1
               AND m.id IN (SELECT value FROM json_each(?))
               AND NOT EXISTS (SELECT 1 FROM memories former
                  WHERE former.sid=m.sid AND former.source=m.source AND former.kind='fact'
                  AND former.active=0 AND m.kind='episode')""",
            sid,
            pack([h["id"] for h in hits]),
        )
        valid = {row["id"] for row in live}
        return [h for h in hits if h["id"] in valid]
