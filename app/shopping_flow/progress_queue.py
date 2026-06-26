from __future__ import annotations

import asyncio
from contextvars import ContextVar

# ── ContextVar: queue bám theo context hiện tại, không cần truyền session_id ──
_current_queue: ContextVar[asyncio.Queue | None] = ContextVar("_current_queue", default=None)


def bind_queue(queue: asyncio.Queue) -> None:
    """Gắn một queue vào context hiện tại (gọi ở chat_routes trước khi chạy runner)."""
    _current_queue.set(queue)


def push(status_text: str, progress_percent: int) -> None:
    """Gửi progress chunk vào queue. Handler gọi từ bất kỳ đâu: push("...", N)."""
    q = _current_queue.get()
    if q:
        q.put_nowait({
            "type": "progress",
            "statusText": status_text,
            "progressPercent": progress_percent,
        })
