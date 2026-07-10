
import json
import traceback

from app.services.agent_ops.decorators import trace, agent, operation, tool

from app.schemas.ui_chunks import A2UIChunk, MessageChunk
from app.services.llm.generate_final_summary_stream_service import generate_final_summary_stream
from app.services.agent_ops.chat_context import set_agentops_chat_context, apply_agentops_wrapper_span_attributes


@operation(name="GenerateFinalShoppingSummary")
async def generate_final_summary_with_llm(
        whitelist: list[dict],
        original_keyword: str = "",
        pending_product_ids: list[str] | None = None,
        session_id: str | None = None,
        progress_offset: int = 0,
):
    """Build a final recommendation report from user likes and candidates.

    Args:
        whitelist: list of product dicts (fetched from Redis cache).
        original_keyword: original search keyword.
        pending_product_ids: IDs of pending products (not yet interacted).
        session_id: session ID to fetch pending product details from Redis.
        progress_offset: Starting percentage for progress yields.
    """
    set_agentops_chat_context(
        session_id=session_id,
        phase="FINAL_SUMMARY",
        extra={"agentops.workflow": "ShoppingChatWorkflow"},
    )
    apply_agentops_wrapper_span_attributes(
        tool_name="GenerateFinalShoppingSummary",
        operation_name="GenerateFinalShoppingSummary",
    )

    if not whitelist:
        return

    pending_product_ids = pending_product_ids or []

    # ── offset + 1%: Khởi động tổng hợp ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": f"📋 Bắt đầu tổng hợp {len(whitelist)} sản phẩm bạn thích...",
                "progressPercent": progress_offset + 1,
            },
        }
    )

    # Build selected_products directly from whitelist dicts (already from Redis)
    whitelist_ids = {str(p.get("product_id") or p.get("productId")) for p in whitelist}

    selected_products = []
    for prod_dict in whitelist:
        img_url = prod_dict.get("main_image", "")
        if img_url and img_url.startswith("data:image"):
            img_url = ""

        selected_products.append(
            {
                "Tên": prod_dict.get("name", "N/A"),
                "Giá": f"{int(prod_dict.get('price_current', 0)):,} {prod_dict.get('currency', 'VND')}",
                "Đánh giá": f"{prod_dict.get('rating_star', 0)} ⭐",
                "Đã bán": prod_dict.get("sold_count", "Không có dữ liệu"),
                "Shop": prod_dict.get("shop", {}).get("shop_name", "N/A") if isinstance(prod_dict.get("shop"), dict) else str(prod_dict.get("shop", "N/A")),
                "Ảnh": img_url,
                "Link": prod_dict.get("product_url", ""),
            }
        )

    # ── offset + 8%: Phân loại sản phẩm ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": f"🔍 Đã chọn {len(selected_products)} mẫu yêu thích. Tìm ứng viên bổ sung...",
                "progressPercent": progress_offset + 8,
            },
        }
    )

    # Build candidates from pending_product_ids (fetch details from Redis)
    ai_candidates = []
    pending_non_interacted = [pid for pid in pending_product_ids if pid not in whitelist_ids]

    if pending_non_interacted and session_id:
        from app.services import redis_service
        pending_batch = await redis_service.get_cached_products_batch(
            session_id, pending_non_interacted[:20]  # limit to 20 candidates
        )
        for p_dict in pending_batch:
            if not p_dict:
                continue
            img_url = p_dict.get("main_image", "")
            if img_url and img_url.startswith("data:image"):
                img_url = ""
            ai_candidates.append(
                {
                    "Tên": p_dict.get("name", "N/A"),
                    "Giá": f"{int(p_dict.get('price_current', 0)):,} VND",
                    "Đánh giá": f"{p_dict.get('rating_star', 0)} ⭐",
                    "Đã bán": p_dict.get("sold_count", "Không có dữ liệu"),
                    "Shop": p_dict.get("shop", {}).get("shop_name", "N/A") if isinstance(p_dict.get("shop"), dict) else str(p_dict.get("shop", "N/A")),
                    "Ảnh": img_url,
                    "Link": p_dict.get("product_url", ""),
                }
            )

    # ── offset + 14%: Xây dựng danh sách ứng viên ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": f"✅ Phân tích {len(selected_products)} sản phẩm yêu thích. Chuẩn bị prompt AI...",
                "progressPercent": progress_offset + 14,
            },
        }
    )

    prompt = f"""Dựa trên dữ liệu dưới đây, hãy áp dụng hướng dẫn hệ thống để viết báo cáo mua sắm:

[TỪ KHÓA GỐC]: "{original_keyword}"
[ĐÃ THÍCH]: {json.dumps(selected_products, ensure_ascii=False)}
[ỨNG VIÊN]: {json.dumps(ai_candidates, ensure_ascii=False)}
"""

    # ── offset + 18%: Gọi LLM để viết báo cáo ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "🧠 AI đang suy ngẫm để viết báo cáo tư vấn chuyên sâu cho bạn...",
                "progressPercent": progress_offset + 18,
            },
        }
    )

    try:
        stream_count = 0
        async for text_chunk in generate_final_summary_stream(prompt):
            stream_count += 1
            if text_chunk:
                yield MessageChunk(content=text_chunk)
            # Dynamic progress: Từ offset+18% đến offset+28%
            if stream_count % 10 == 0:
                progress = min(progress_offset + 28, progress_offset + 18 + (stream_count // 5))
                yield A2UIChunk(
                    a2ui={
                        "type": "a2ui_processing_status",
                        "data": {
                            "statusText": f"✍️ AI đang viết... ({stream_count} đoạn)",
                            "progressPercent": progress,
                        },
                    }
                )
    except Exception as exc:
        print(f"Error generating final summary: {exc}")
        traceback.print_exc()
        yield MessageChunk(
            content="\n\n*Hệ thống đang quá tải, không thể tạo báo cáo tóm tắt lúc này. Bạn vui lòng xem lại danh sách ở trên nhé!*"
        )

    # ── offset + 30%: Hoàn tất LLM stream ──
    yield A2UIChunk(
        a2ui={
            "type": "a2ui_processing_status",
            "data": {
                "statusText": "✓ Hoàn tất báo cáo từ AI!",
                "progressPercent": progress_offset + 30,
            },
        }
    )


