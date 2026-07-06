from __future__ import annotations

import hashlib
from contextvars import ContextVar
from typing import Any

from opentelemetry import trace


_agentops_chat_context: ContextVar[dict[str, str]] = ContextVar(
    "agentops_chat_context",
    default={},
)

PHASE_TAGS: dict[str, tuple[str, str]] = {
    "INIT": ("1", "INIT"),
    "CATEGORY_DRILLDOWN": ("1.1", "CATEGORY_DRILLDOWN"),
    "QUESTIONNAIRE": ("1.2", "QUESTIONNAIRE"),
    "PRODUCT_SWIPE": ("2", "PRODUCT_SWIPE"),
    "FINAL_SUMMARY": ("3", "FINAL_SUMMARY"),
    "DONE": ("4", "DONE"),
    "ERROR": ("0", "ERROR"),
    "OUTFIT_RECOMMENDATION": ("5", "OUTFIT_RECOMMENDATION"),
    "OUTFIT_RECOMMENDATION_SEARCH": ("5.1", "OUTFIT_RECOMMENDATION_SEARCH"),
    "VTO_REQUEST": ("6", "VTO_REQUEST"),
    "VTO_BACKGROUND": ("6.1", "VTO_BACKGROUND"),
    "VTO_COMPLETED": ("6.2", "VTO_COMPLETED"),
    "VTO_ERROR": ("6.0", "VTO_ERROR"),
}


def _short_session_id(session_id: str | None) -> str:
    if not session_id:
        return "unknown"

    clean = str(session_id).strip()
    if len(clean) <= 12:
        return clean

    digest = hashlib.sha1(clean.encode("utf-8")).hexdigest()[:8]
    return f"{clean[:4]}-{clean[-4:]}-{digest}"


def _phase_parts(phase: str | None) -> tuple[str, str, str]:
    phase_name = (phase or "INIT").strip().upper()
    phase_index, phase_label = PHASE_TAGS.get(phase_name, ("x", phase_name))
    phase_tag = f"{phase_index}_{phase_label}"
    return phase_index, phase_label, phase_tag


def get_agentops_chat_context() -> dict[str, str]:
    return dict(_agentops_chat_context.get())


def apply_agentops_chat_context() -> None:
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return

    for key, value in get_agentops_chat_context().items():
        span.set_attribute(key, value)


def set_agentops_chat_context(
    *,
    session_id: str | None,
    phase: str | None = None,
    chat_message: str | None = None,
    hidden_action: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    phase_index, phase_name, phase_tag = _phase_parts(phase)
    short_session_id = _short_session_id(session_id)

    tags = [
        "shopping_chat",
        f"session:{short_session_id}",
        f"phase:{phase_tag}",
    ]
    workflow = extra.get("agentops.workflow") if extra else None
    if workflow:
        tags.append(f"workflow:{workflow}")
    if hidden_action:
        tags.append(f"action:{hidden_action}")

    attrs = {
        "agentops.session_id": str(session_id or "unknown"),
        "agentops.session_id_short": short_session_id,
        "agentops.chat.session_id": str(session_id or "unknown"),
        "agentops.chat.session_id_short": short_session_id,
        "agentops.phase.index": phase_index,
        "agentops.phase.name": phase_name,
        "agentops.phase.tag": phase_tag,
        "agentops.tags": ",".join(tags),
        "session.id": str(session_id or "unknown"),
        "session.id_short": short_session_id,
        "chat.phase": phase_tag,
    }

    if chat_message:
        attrs["agentops.chat.preview"] = chat_message.strip()[:120]
    if hidden_action:
        attrs["agentops.hidden_action"] = hidden_action
    if extra:
        attrs.update({key: str(value) for key, value in extra.items() if value is not None})

    _agentops_chat_context.set(attrs)
    apply_agentops_chat_context()
    return attrs
