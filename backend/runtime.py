"""A bounded model → tools → observations loop. One FIFO lane per session."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter

import httpx

from .config import Settings
from .context import Context
from .memory import Memory
from .model import ModelError
from .store import Store, clip, pack
from .tools import Registry, Scope

log = logging.getLogger(__name__)
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


class Runtime:
    def __init__(self, cfg: Settings, store: Store, model, tools: Registry, memory: Memory):
        self.cfg, self.store, self.model, self.tools, self.memory = cfg, store, model, tools, memory
        self.schemas = tools.schemas
        self.context = Context(cfg, store, memory, self.schemas)
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.stopping = False

    def submit(self, sid, question, request_id):
        row, new = self.store.enqueue(sid, question, request_id)
        if new:
            scope = Scope(sid, row["id"], question)
            lane = self.locks.setdefault(sid, asyncio.Lock())
            task = asyncio.create_task(self._run(scope, lane))
            self.tasks[scope.rid] = task
            task.add_done_callback(lambda task: self._finished(scope, task))
        return {"id": row["id"], "status": row["status"], "new": new}

    def _finished(self, s, task):
        self.tasks.pop(s.rid, None)
        # Cancellation can occur before the coroutine first executes.
        if task.cancelled():
            status = self.store.one("SELECT status FROM runs WHERE id=?", s.rid)
            if status and status["status"] not in TERMINAL:
                self.store.end(
                    s.rid, "interrupted" if self.stopping else "cancelled", error="任务已停止"
                )
        if not self.busy(s.sid):
            self.locks.pop(s.sid, None)

    def busy(self, sid):
        return bool(
            self.store.one("SELECT 1 FROM runs WHERE sid=? AND status IN ('running','queued')", sid)
        )

    def cancel(self, rid):
        if task := self.tasks.get(rid):
            task.cancel()
            return True
        return False

    async def shutdown(self):
        self.stopping = True
        jobs = list(self.tasks.values())
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def _run(self, s: Scope, lane):
        usage = Counter()
        try:
            async with lane:
                self.store.start(s.rid)
                async with asyncio.timeout(self.cfg.run_timeout):
                    answer = await self._loop(s, usage)
                    # Episodes are materialized before this turn can move into the rolling summary.
                    try:
                        await self.memory.save(
                            s.sid,
                            s.rid,
                            "episode",
                            clip(s.question, 45),
                            "用户：" + clip(s.question, 220) + "\n助手：" + clip(answer, 210),
                        )
                    except Exception as e:
                        self.store.event(
                            s.rid, "warning", message="本轮未能建立记忆索引，原对话已保留"
                        )
                        log.warning("episode skipped (%s)", type(e).__name__)
                    self.store.end(s.rid, "completed", answer=answer, usage=usage)
        except asyncio.CancelledError:
            self.store.end(
                s.rid,
                "interrupted" if self.stopping else "cancelled",
                error="运行已停止，已成功的操作仍然保留",
                usage=usage,
            )
        except TimeoutError:
            self.store.end(
                s.rid, "failed", error="本轮执行超时，已停止。请先查看已完成的操作。", usage=usage
            )
        except (ModelError, ValueError) as e:
            self.store.end(s.rid, "failed", error=clip(str(e), 240), usage=usage)
        except Exception as e:
            log.error("run %s failed (%s)", s.rid, type(e).__name__)
            self.store.end(
                s.rid, "failed", error="执行遇到内部错误，请查看本轮执行记录", usage=usage
            )

    async def _infer(self, s, messages, step):
        pending = []
        last = time.monotonic()
        emitted = False

        def flush():
            nonlocal last, emitted
            if pending:
                self.store.event(s.rid, "delta", text="".join(pending), step=step)
                pending.clear()
                emitted = True
                last = time.monotonic()

        def on_text(chunk):
            pending.append(chunk)
            if not emitted or time.monotonic() - last >= 0.055:
                flush()

        for attempt in range(3):
            try:
                response = await self.model.complete(messages, self.schemas, on_text)
                flush()
                return response
            except ModelError as exc:
                # Repeating a partly streamed answer could interleave two different decisions.
                if emitted or not exc.retry or attempt == 2:
                    raise
                self.store.event(s.rid, "retry", name="model", attempt=attempt + 2, reason=str(exc))
                await asyncio.sleep(0.4 * 2**attempt)

    async def _execute(self, s, call, step, counts):
        started = time.monotonic()
        try:
            tool, args = self.tools.parse(call.name, call.arguments)
            params = args.model_dump(mode="json", exclude={"purpose"}, exclude_unset=True)
            intent = args.purpose or tool.description.split("。")[0]
        except ValueError as exc:
            error = clip(str(exc), 240)
            self.store.event(
                s.rid,
                "tool_start",
                step=step,
                call_id=call.id,
                name=call.name,
                purpose="检查工具参数",
                params={"raw": clip(call.arguments, 300)},
            )
            self.store.event(
                s.rid,
                "tool_end",
                step=step,
                call_id=call.id,
                name=call.name,
                ok=False,
                error=error,
                duration_ms=0,
            )
            return {"ok": False, "error": error}
        self.store.event(
            s.rid,
            "tool_start",
            step=step,
            call_id=call.id,
            name=call.name,
            purpose=intent,
            params=params,
        )
        signature = (call.name, pack(args.model_dump(mode="json", exclude={"purpose"})))
        counts[signature] += 1
        if counts[signature] >= 3:
            msg = "同一工具以相同参数重复三次，已停止执行。请核对已完成的操作。"
            self.store.event(
                s.rid,
                "tool_end",
                step=step,
                call_id=call.id,
                name=call.name,
                ok=False,
                error=msg,
                duration_ms=0,
            )
            raise ModelError(msg)
        for attempt in range(2):
            try:
                async with asyncio.timeout(self.cfg.tool_timeout):
                    data = await tool.run(s, args)
                value = {"ok": True, "output": self.tools.observation(s, tool.name, data)}
                break
            except (TimeoutError, httpx.HTTPError) as exc:
                timeout = isinstance(exc, (TimeoutError, httpx.TimeoutException))
                message = "工具超时" if timeout else "外部接口请求失败"
                if attempt == 0 and tool.retry:
                    self.store.event(s.rid, "retry", name=tool.name, attempt=2, reason=message)
                    await asyncio.sleep(0.25)
                    continue
                value = {"ok": False, "error": message + "。请保留未完成状态，不要虚构结果。"}
                break
            except asyncio.CancelledError:
                self.store.event(
                    s.rid,
                    "tool_end",
                    step=step,
                    call_id=call.id,
                    name=call.name,
                    ok=False,
                    error="操作被中断",
                    duration_ms=round((time.monotonic() - started) * 1000),
                )
                raise
            except ValueError as exc:
                value = {"ok": False, "error": clip(str(exc), 220)}
                break
            except Exception as exc:
                log.warning("tool %s failed (%s)", tool.name, type(exc).__name__)
                value = {"ok": False, "error": "工具执行异常或外部数据格式不可用"}
                break
        self.store.event(
            s.rid,
            "tool_end",
            step=step,
            call_id=call.id,
            name=call.name,
            duration_ms=round((time.monotonic() - started) * 1000),
            **value,
        )
        return value

    async def _loop(self, s, usage):
        groups = []
        counts = Counter()
        hits = await self.context.recall(s)
        for step in range(1, self.cfg.max_steps + 1):
            messages, stats = self.context.build(s, hits, groups)
            self.store.tick(s.rid, step, stats, usage)
            self.store.event(s.rid, "model_start", step=step, estimated=stats["estimated"])
            begin = time.monotonic()
            reply = await self._infer(s, messages, step)
            usage.update(reply.usage)
            self.store.tick(s.rid, step, stats, usage)
            self.store.event(
                s.rid,
                "model_end",
                step=step,
                decision="tools" if reply.calls else "answer",
                usage=reply.usage,
                duration_ms=round((time.monotonic() - begin) * 1000),
            )
            if not reply.calls:
                if not reply.text.strip():
                    raise ModelError("模型没有给出答复")
                return reply.text
            group = [
                {
                    "role": "assistant",
                    "content": reply.text or None,
                    "tool_calls": [c.message() for c in reply.calls],
                }
            ]
            for call in reply.calls:
                observation = await self._execute(s, call, step, counts)
                group.append(
                    {"role": "tool", "tool_call_id": call.id, "content": pack(observation)}
                )
            groups.append(group)
        raise ModelError(f"达到 {self.cfg.max_steps} 步上限，已停止。请查看本轮执行记录。")
