"""Side effects are scoped by the caller. The model never supplies session IDs."""

from __future__ import annotations

import ast
import json
import operator
import re
from datetime import datetime
from decimal import Decimal, DecimalException, localcontext
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import now
from .store import Store, pack, uid


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    purpose: str = Field(
        default="", max_length=80, description="给用户展示的一句动作说明，例如核对活动预算。"
    )


class TodoArgs(Args):
    action: Literal["list", "create", "update", "complete", "delete"]
    id: str | None = Field(
        default=None, pattern="^[a-z0-9]{8,16}$", description="修改、完成、删除时使用的真实待办 ID"
    )
    title: str | None = Field(default=None, min_length=1, max_length=160)
    due: str | None = Field(
        default=None,
        max_length=32,
        description="本地 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM。更新时传 null 清除日期。",
    )
    done: bool | None = Field(
        default=None, strict=True, description="创建或更新时指定完成状态，新建时默认未完成"
    )

    @field_validator("due")
    @classmethod
    def calendar(cls, due):
        if due is None:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?", due):
            raise ValueError("日期示例 2026-06-01T15:00")
        dt = datetime.fromisoformat(due)
        return dt.isoformat(timespec="minutes") if len(due) > 10 else dt.date().isoformat()

    @model_validator(mode="after")
    def fields_for_action(self):
        if self.action in {"update", "complete", "delete"} and not self.id:
            raise ValueError("请指定待办 ID")
        if self.action == "create" and not self.title:
            raise ValueError("新建待办需要标题")
        if self.action in {"create", "list"} and self.id:
            raise ValueError("查询或新建时无需传 ID")
        if self.action == "update" and not (
            self.title or self.done is not None or "due" in self.model_fields_set
        ):
            raise ValueError("至少指定一个要更新的字段")
        return self


def change_todo(store: Store, sid: str, a: TodoArgs, rid: str | None = None):
    """Write both business record and repeat receipt in one SQLite transaction."""
    if a.action == "list":
        return {"items": store.todos(sid)}
    op = a.model_dump(exclude={"purpose"}, exclude_unset=True)
    if a.action == "create":
        op = {"action": "create", "title": a.title, "due": a.due, "done": a.done is True}
    key = json.dumps(op, sort_keys=True, ensure_ascii=False)
    if rid:
        cached = store.one("SELECT result FROM receipts WHERE run=? AND operation=?", rid, key)
        if cached:
            return {**json.loads(cached["result"]), "replayed": True}
    ts = now()
    with store.db as db:
        if a.action == "create":
            ident = uid()[:12]
            db.execute(
                "INSERT INTO todos(id,sid,title,due,done,created,updated) VALUES(?,?,?,?,?,?,?)",
                (ident, sid, a.title, a.due, a.done is True, ts, ts),
            )
        else:
            ident = a.id
            row = store.one("SELECT * FROM todos WHERE sid=? AND id=?", sid, ident)
            if not row:
                raise ValueError("当前会话未找到该待办，请先用 list 核对 ID")
            if a.action == "delete":
                db.execute("DELETE FROM todos WHERE sid=? AND id=?", (sid, ident))
            else:
                if a.action == "complete":
                    row["done"] = True
                else:
                    if a.title:
                        row["title"] = a.title
                    if "due" in a.model_fields_set:
                        row["due"] = a.due
                    if a.done is not None:
                        row["done"] = a.done
                db.execute(
                    "UPDATE todos SET title=?,due=?,done=?,updated=? WHERE sid=? AND id=?",
                    (row["title"], row["due"], row["done"], ts, sid, ident),
                )
        if a.action == "delete":
            data = {"action": "deleted", "deleted": ident}
            if store.session(sid)["state"].get("last_todo_id") == ident:
                store.state(sid, last_todo_id=None)
        else:
            row = store.one("SELECT id,title,due,done FROM todos WHERE sid=? AND id=?", sid, ident)
            data = {
                "action": {"create": "created", "update": "updated", "complete": "completed"}[
                    a.action
                ],
                "item": {**row, "done": bool(row["done"])},
            }
            store.state(sid, last_todo_id=ident)
        db.execute("UPDATE sessions SET updated=? WHERE id=?", (ts, sid))
        if rid:
            db.execute("INSERT INTO receipts VALUES(?,?,?)", (rid, key, pack(data)))
    return data


class CalcArgs(Args):
    expression: str = Field(
        min_length=1,
        max_length=180,
        description="仅数字、括号、+ - * / // % ** ，百分之十用 0.1 表示",
    )


def floor_divmod(left: Decimal, right: Decimal) -> tuple[Decimal, Decimal]:
    """Match Python // and % semantics. Decimal divmod truncates toward zero."""
    quotient, remainder = divmod(left, right)
    if remainder and (remainder < 0) != (right < 0):
        quotient -= 1
        remainder += right
    return quotient, remainder


def calculate(expression: str):
    """Parse, never evaluate Python. Limit the grammar, AST, exponent and magnitude."""
    ops = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
        ast.FloorDiv: lambda x, y: floor_divmod(x, y)[0],
        ast.Mod: lambda x, y: floor_divmod(x, y)[1],
    }
    if not re.fullmatch(r"[0-9. ()*/%+-]{1,180}", expression):
        raise ValueError("只支持十进制数字和算术运算")
    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 80:
            raise ValueError("表达式过长")

        def visit(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                literal = ast.get_source_segment(expression, node)
                if len(literal) > 32:
                    raise ValueError("数字过长")
                return Decimal(literal)
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                return (-1 if isinstance(node.op, ast.USub) else 1) * visit(node.operand)
            if isinstance(node, ast.BinOp) and type(node.op) in ops:
                left, right = visit(node.left), visit(node.right)
                if isinstance(node.op, ast.Pow) and (abs(right) > 12 or right != int(right)):
                    raise ValueError("指数需为 -12 到 12 的整数")
                result = ops[type(node.op)](left, right)
                if not result.is_finite() or abs(result) > Decimal("1e60"):
                    raise ValueError("数值超出计算范围")
                return result
            raise ValueError("不支持该表达式")

        with localcontext() as ctx:
            ctx.prec = 34
            ctx.Emin = -100
            ctx.Emax = 100
            value = visit(tree.body)
            return {
                "expression": expression,
                "result": format(value.normalize(), "f") if value else "0",
            }
    except (SyntaxError, DecimalException, ArithmeticError, RecursionError):
        raise ValueError("算术表达式无效，请检查括号、除数和数值范围") from None


class DocsArgs(Args):
    path: str | None = Field(
        default=None,
        min_length=1,
        max_length=240,
        description="不传时列出文档。只传列表中相对路径，支持 UTF-8 Markdown 和 txt。",
    )


def read_docs(root: Path, path: str | None):
    root = root.resolve()

    def allowed(file):
        return (
            file.suffix.lower() in {".txt", ".md"}
            and file.resolve().is_relative_to(root)
            and file.is_file()
            and not file.is_symlink()
            and not any(s.startswith(".") for s in file.relative_to(root).parts)
        )

    if not path:
        return {
            "documents": sorted(
                p.relative_to(root).as_posix() for p in root.rglob("*") if allowed(p)
            )[:100]
        }
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts or not allowed(root / relative):
        raise ValueError("未找到文档或超出文档目录，请先列出文档")
    file = root / relative
    if file.stat().st_size > 512 * 1024:
        raise ValueError("单个文档上限为 512 KiB")
    try:
        body = file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        raise ValueError("文档不可读，请检查 UTF-8 编码") from None
    return {"path": path, "content": body}
