"""进程内轻量短期会话记忆缓冲（SessionTurnBuffer）。

解决两类核心痛点：
1. 游客会话不落 PostgreSQL、不存长期偏好，但同一浏览器 session_id 内连续对话
   （如「我好饿」→ 欧米问要不要看零食 → 「要」）必须保有短期上下文，不能每轮失忆；
2. 登录用户在 PG 异步落库/缓存边界，也能稳定读取最近几轮完整问答与待确认问题。

约束：
- 纯内存、按身份、对话和 session_id 隔离、TTL 30 分钟、LRU 上限 500 个会话；
- 不持久化到数据库，不写入用户长期偏好，不破坏游客隔离与部署安全边界。
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

_DEFAULT_TTL_SECONDS = 1800
_MAX_SESSIONS = 500
_MAX_TURNS = 6


def extract_pending_question(answer: str) -> str | None:
    """从欧米回复中提取末尾引导性问句（供下一轮「要/好/行」承接）。"""
    text = (answer or "").strip()
    if "？" not in text and "?" not in text:
        return None
    tail = max(text.rfind("？"), text.rfind("?"))
    start = max(
        text.rfind("。", 0, tail),
        text.rfind("！", 0, tail),
        text.rfind("\n", 0, tail),
        text.rfind("~", 0, tail),
        text.rfind("～", 0, tail),
    ) + 1
    question = text[start : tail + 1].strip()
    return question[:180] or None


@dataclass
class _SessionMemory:
    updated_at: float = field(default_factory=time.monotonic)
    turns: list[dict[str, str]] = field(default_factory=list)
    last_query: str = ""
    last_answer: str = ""
    last_intent: str = ""
    pending_question: str | None = None
    last_products: list[dict[str, Any]] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "last_query": self.last_query,
            "last_answer": self.last_answer,
            "last_intent": self.last_intent,
            "pending_question": self.pending_question,
            "last_products": list(self.last_products),
            "constraints": dict(self.constraints),
            "recent_turns": [
                {
                    "user_query": self.turns[i]["content"],
                    "assistant_answer": self.turns[i + 1]["content"],
                }
                for i in range(0, len(self.turns) - 1, 2)
                if self.turns[i].get("role") == "user" and self.turns[i + 1].get("role") == "assistant"
            ],
            "messages": list(self.turns),
        }


class SessionTurnBuffer:
    """按服务端解析的身份、对话和会话隔离短期记忆。"""

    def __init__(self, *, max_sessions: int = _MAX_SESSIONS, ttl_seconds: int = _DEFAULT_TTL_SECONDS):
        self._max_sessions = max_sessions
        self._ttl_seconds = ttl_seconds
        self._store: OrderedDict[tuple[str, str, str], _SessionMemory] = OrderedDict()

    def _evict_expired(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._store.items() if now - v.updated_at > self._ttl_seconds]
        for key in expired:
            self._store.pop(key, None)
        while len(self._store) > self._max_sessions:
            self._store.popitem(last=False)

    def get_snapshot(self, session_id: str, *, user_id: str, conversation_id: str = "") -> dict[str, Any]:
        if not session_id or not user_id:
            return {}
        key = (user_id, conversation_id, session_id)
        self._evict_expired()
        entry = self._store.get(key)
        if entry is None:
            return {}
        self._store.move_to_end(key)
        return entry.to_snapshot()

    def record_turn(
        self,
        session_id: str,
        *,
        user_id: str,
        conversation_id: str = "",
        user_query: str,
        assistant_answer: str,
        intent: str = "",
        products: list[dict[str, Any]] | None = None,
        constraints: dict[str, Any] | None = None,
    ) -> None:
        if not session_id or not user_id or not user_query:
            return
        key = (user_id, conversation_id, session_id)
        self._evict_expired()
        entry = self._store.get(key)
        if entry is None:
            entry = _SessionMemory()
            self._store[key] = entry
        else:
            self._store.move_to_end(key)

        entry.updated_at = time.monotonic()
        entry.last_query = user_query[:240]
        entry.last_answer = (assistant_answer or "")[:400]
        if intent:
            entry.last_intent = intent
        entry.pending_question = extract_pending_question(assistant_answer or "")

        if products:
            entry.last_products = [
                {
                    "product_id": p.get("product_id", ""),
                    "title": str(p.get("title", ""))[:60],
                    "brand": p.get("brand", ""),
                    "price": p.get("price", 0),
                }
                for p in products[:10]
                if isinstance(p, dict) and p.get("product_id")
            ]

        if constraints:
            clean = {k: v for k, v in constraints.items() if v not in (None, "", [], 0)}
            if clean.get("category") and entry.constraints.get("category") and clean["category"] != entry.constraints["category"]:
                entry.constraints = clean
            else:
                entry.constraints.update(clean)

        entry.turns.append({"role": "user", "content": user_query[:300]})
        entry.turns.append({"role": "assistant", "content": (assistant_answer or "")[:400]})
        if len(entry.turns) > _MAX_TURNS * 2:
            entry.turns = entry.turns[-_MAX_TURNS * 2 :]

    def clear(self, session_id: str, *, user_id: str, conversation_id: str = "") -> None:
        self._store.pop((user_id, conversation_id, session_id), None)


_buffer: SessionTurnBuffer | None = None


def get_session_turn_buffer() -> SessionTurnBuffer:
    global _buffer
    if _buffer is None:
        _buffer = SessionTurnBuffer()
    return _buffer
