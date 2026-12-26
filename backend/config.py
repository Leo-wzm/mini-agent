from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

ZONE = ZoneInfo(os.getenv("TZ", "Asia/Shanghai"))


def now() -> str:
    return datetime.now(ZONE).isoformat(timespec="milliseconds")


def read_secret(path: str) -> str:
    if not path:
        return ""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return ""
    for line in lines:
        if re.fullmatch(r"sk-[\w-]{16,}", line.strip(), flags=re.ASCII):
            return line.strip()
    return ""


@dataclass(frozen=True)
class Settings:
    data: Path = Path("data")
    docs: Path = Path("sample_docs")
    models: Path = Path("models")
    web: Path = Path("frontend/dist")
    api_base: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    key: str = field(default="", repr=False)
    context_budget: int = 16000
    keep_turns: int = 10
    max_steps: int = 10
    tool_timeout: float = 20
    model_timeout: float = 60
    run_timeout: float = 240

    @classmethod
    def load(cls):
        base = os.getenv("LLM_BASE_URL", cls.api_base).rstrip("/")
        host = urlparse(base)
        if (
            host.scheme not in {"https", "http"}
            or not host.hostname
            or host.username
            or host.password
        ):
            raise ValueError("Invalid LLM_BASE_URL")
        key = os.getenv("LLM_API_KEY", "").strip()
        # Never forward a DeepSeek file credential to a custom proxy.
        if not key and host.scheme == "https" and host.hostname == "api.deepseek.com":
            key = (
                read_secret(os.getenv("DEEPSEEK_KEY_FILE", ""))
                or os.getenv("DEEPSEEK_API_KEY", "").strip()
            )
        return cls(
            data=Path(os.getenv("DATA_DIR", "data")),
            docs=Path(os.getenv("DOCS_DIR", "sample_docs")),
            models=Path(os.getenv("MODEL_DIR", "models")),
            web=Path(os.getenv("WEB_DIR", "frontend/dist")),
            api_base=base,
            model=os.getenv("LLM_MODEL", cls.model),
            key=key,
            context_budget=max(6000, int(os.getenv("CONTEXT_BUDGET", "16000"))),
            keep_turns=max(1, int(os.getenv("KEEP_TURNS", "10"))),
            max_steps=min(30, max(1, int(os.getenv("MAX_STEPS", "10")))),
            tool_timeout=float(os.getenv("TOOL_TIMEOUT", "20")),
            model_timeout=float(os.getenv("MODEL_TIMEOUT", "60")),
            run_timeout=float(os.getenv("RUN_TIMEOUT", "240")),
        )
