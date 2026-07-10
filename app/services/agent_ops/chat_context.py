from __future__ import annotations

import hashlib
import logging
from contextvars import ContextVar
from functools import wraps
from typing import Any, Sequence

from opentelemetry import trace

logger = logging.getLogger(__name__)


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
    "VTO": ("6", "VTO"),
    "VTO_REQUEST": ("6", "VTO_REQUEST"),
    "VTO_BACKGROUND": ("6.1", "VTO_BACKGROUND"),
    "VTO_COMPLETED": ("6.2", "VTO_COMPLETED"),
    "VTO_ERROR": ("6.0", "VTO_ERROR"),
    "VTO_WS": ("6.3", "VTO_WS"),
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
    model: str | None = None,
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
        "shopping.session_id": str(session_id or "unknown"),
        "shopping.session_id_short": short_session_id,
        "shopping.phase": phase_name,
        "shopping.phase.tag": phase_tag,
        "shopping.workflow": workflow or "unknown",
    }

    if chat_message:
        attrs["agentops.chat.preview"] = chat_message.strip()[:120]
    if hidden_action:
        attrs["agentops.hidden_action"] = hidden_action
        attrs["shopping.hidden_action"] = hidden_action
    if model:
        attrs["shopping.model"] = model
    if extra:
        for key, value in extra.items():
            if value is None:
                continue
            if isinstance(value, (str, int, float, bool)):
                attrs[key] = value
            else:
                attrs[key] = str(value)

    attrs["tags.session"] = f"session:{short_session_id}"
    attrs["tags.phase"] = f"phase:{phase_tag}"
    if workflow:
        attrs["tags.workflow"] = f"workflow:{workflow}"

    _agentops_chat_context.set(attrs)
    apply_agentops_chat_context()
    return attrs

def update_agentops_trace_tags(
    *,
    session_id: str | None,
    phase: str | None,
    workflow: str = "ShoppingChatWorkflow",
    chat_message: str | None = None,
    hidden_action: str | None = None,
    user_id: str | None = None,
    extra_tags: Sequence[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Update tags/metadata cho ROOT TRACE hiện tại của AgentOps.

    Lưu ý:
    - Cột Tags trên AgentOps dashboard đọc từ trace metadata tags.
    - Không dùng span.set_attribute("agentops.tags", ...) cho mục tiêu hiển thị ở cột Tags.
    """
    phase_index, phase_name, phase_tag = _phase_parts(phase)
    short_session_id = _short_session_id(session_id)

    tags = [
        "shopping_chat",
        f"workflow:{workflow}",
        f"session:{short_session_id}",
        f"phase:{phase_tag}",
    ]

    if hidden_action:
        tags.append(f"action:{hidden_action}")

    if user_id:
        tags.append(f"user:{str(user_id)[:8]}")

    if extra_tags:
        for tag in extra_tags:
            if tag and tag not in tags:
                tags.append(tag)

    metadata: dict[str, Any] = {
        "tags": tags,

        # Metadata để xem/filter sâu trong raw trace
        "session_id": str(session_id or "unknown"),
        "session_id_short": short_session_id,
        "phase": phase_name,
        "phase_index": phase_index,
        "phase_tag": phase_tag,
        "workflow": workflow,
    }

    if chat_message:
        metadata["chat_preview"] = chat_message[:160]

    if hidden_action:
        metadata["hidden_action"] = hidden_action

    if user_id:
        metadata["user_id"] = str(user_id)

    if extra_metadata:
        metadata.update({
            key: value
            for key, value in extra_metadata.items()
            if value is not None
        })

    try:
        import agentops

        update_fn = getattr(agentops, "update_trace_metadata", None)
        if callable(update_fn):
            update_fn(metadata)
        else:
            logger.warning(
                "[AgentOpsContext] agentops.update_trace_metadata is not available. "
                "Trace tags were not pushed to dashboard."
            )

    except Exception as exc:
        # Không để lỗi telemetry làm crash luồng chat
        logger.warning(
            "[AgentOpsContext] Failed to update trace metadata: %s",
            exc,
            exc_info=True,
        )

    return metadata


def apply_agentops_span_attributes(
    span_name: str | None = None,
    tool_name: str | None = None,
    operation_name: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Apply shopping context as OpenTelemetry span attributes for AgentOps dashboard filtering."""
    span = trace.get_current_span()
    if span is None or not span.is_recording():
        return

    ctx = get_agentops_chat_context()

    for key in (
        "agentops.session_id",
        "agentops.session_id_short",
        "agentops.chat.session_id",
        "agentops.chat.session_id_short",
        "agentops.phase.index",
        "agentops.phase.name",
        "agentops.phase.tag",
        "agentops.chat.preview",
        "agentops.hidden_action",
        # "agentops.tags",
        "shopping.session_id",
        "shopping.session_id_short",
        "shopping.phase",
        "shopping.phase.tag",
        "shopping.workflow",
        "shopping.hidden_action",
        "shopping.model",
        "session.id",
        "session.id_short",
        "chat.phase",
    ):
        value = ctx.get(key)
        if value:
            span.set_attribute(key, value)

    # for key in ("tags.session", "tags.phase", "tags.workflow"):
    #     value = ctx.get(key)
    #     if value:
    #         span.set_attribute(key, value)

    if span_name:
        span.set_attribute("span.name", span_name)
    if tool_name:
        span.set_attribute("shopping.tool_name", tool_name)
    if operation_name:
        span.set_attribute("shopping.operation_name", operation_name)

    if extra:
        for key, value in extra.items():
            if value is None:
                continue
            if isinstance(value, (str, int, float, bool)):
                span.set_attribute(key, value)
            else:
                try:
                    span.set_attribute(key, str(value))
                except Exception:
                    pass

    logger.info(
        "[AgentOpsContext] session=%s phase=%s workflow=%s operation=%s tool=%s",
        ctx.get("shopping.session_id_short", "?"),
        ctx.get("shopping.phase", "?"),
        ctx.get("shopping.workflow", "?"),
        operation_name,
        tool_name,
    )


def with_agentops_span_context(
    *,
    span_name: str | None = None,
    tool_name: str | None = None,
    operation_name: str | None = None,
    extra: dict[str, Any] | None = None,
):
    """Decorator that applies the current chat context to the wrapped span."""

    def decorator(func):
        if getattr(func, "__agentops_span_context_wrapped__", False):
            return func

        if getattr(func, "__code__", None) and bool(func.__code__.co_flags & 0x80):
            @wraps(func)
            async def async_wrapper(*args, **kwargs):
                apply_agentops_span_attributes(
                    span_name=span_name,
                    tool_name=tool_name,
                    operation_name=operation_name,
                    extra=extra,
                )
                return await func(*args, **kwargs)

            setattr(async_wrapper, "__agentops_span_context_wrapped__", True)
            return async_wrapper

        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            apply_agentops_span_attributes(
                span_name=span_name,
                tool_name=tool_name,
                operation_name=operation_name,
                extra=extra,
            )
            return func(*args, **kwargs)

        setattr(sync_wrapper, "__agentops_span_context_wrapped__", True)
        return sync_wrapper

    return decorator


def apply_agentops_wrapper_span_attributes(
    span_name: str | None = None,
    tool_name: str | None = None,
    operation_name: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Mark workflow/tool wrapper spans as non-countable for business cost metrics."""
    wrapper_extra: dict[str, Any] = {
        "business.cost.countable": False,
        "business.cost.source": "wrapper_span",
    }
    if extra:
        wrapper_extra.update(extra)

    apply_agentops_span_attributes(
        span_name=span_name,
        tool_name=tool_name,
        operation_name=operation_name,
        extra=wrapper_extra,
    )
