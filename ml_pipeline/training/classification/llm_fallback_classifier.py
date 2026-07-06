"""
llm_fallback_classifier.py
==========================
Hybrid LLM fallback cho pipeline phân loại sản phẩm.
Dùng Gemini API để phân loại các mẫu mà Flashtext không match được.

Luồng hoạt động:
1. Flashtext match → score >= threshold → dùng luôn (nhanh, O(N))
2. Flashtext không match hoặc score thấp → gom vào unmatched
3. Gọi LLM batch cho unmatched samples
4. Kết quả LLM → thêm vào training data
"""

import json
import logging
import time
from typing import Dict, List, Tuple

from google import genai
from google.genai import types

from app.services.agent_ops.token_usage_normalizer import (
    set_agentops_llm_usage_from_response,
)

logger = logging.getLogger(__name__)

# Rate limiting: tránh overload API
MAX_REQUESTS_PER_MINUTE = 15
MIN_INTERVAL_SECONDS = 4.0  # 60/15 = 4s giữa mỗi request


class LLMFallbackClassifier:
    """Classifier dùng LLM cho các mẫu không match được bằng Flashtext."""

    def __init__(self, batch_size: int = 20, score_threshold: float = 0.5):
        """
        Parameters
        ----------
        batch_size : int
            Số queries gửi trong 1 API call.
        score_threshold : float
            Ngưỡng confidence tối thiểu để chấp nhận kết quả LLM.
        """
        try:
            from app.core.config import settings
            self.client = genai.Client(api_key=settings.GOOGLE_API_KEY)
        except (ImportError, AttributeError):
            # Fallback: load từ env var
            import os
            api_key = os.environ.get("GOOGLE_API_KEY")
            if not api_key:
                raise RuntimeError("GOOGLE_API_KEY not found in settings or env vars")
            self.client = genai.Client(api_key=api_key)

        self.batch_size = batch_size
        self.score_threshold = score_threshold
        self.last_request_time = 0

        self.config = types.GenerateContentConfig(
            temperature=0.3,
            top_p=0.9,
            response_mime_type="application/json",
            response_schema={
                "type": "OBJECT",
                "properties": {
                    "classifications": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "index": {"type": "INTEGER"},
                                "category_id": {"type": "STRING"},
                                "category_name": {"type": "STRING"},
                                "confidence": {"type": "NUMBER"},
                            },
                            "required": ["index", "category_id", "confidence"],
                        }
                    }
                },
                "required": ["classifications"],
            },
        )

    def _rate_limit(self):
        """Giới hạn tốc độ gọi API."""
        elapsed = time.time() - self.last_request_time
        if elapsed < MIN_INTERVAL_SECONDS:
            time.sleep(MIN_INTERVAL_SECONDS - elapsed)
        self.last_request_time = time.time()

    def _build_prompt(
        self,
        queries: List[str],
        valid_categories: Dict[str, str],
    ) -> str:
        """Build prompt cho 1 batch queries.

        Parameters
        ----------
        queries : list[str]
            Danh sách search queries cần phân loại.
        valid_categories : dict
            Map category_id -> category_path (hierarchy).
        """
        # Giới hạn số category gửi để tránh vượt token limit
        cat_entries = list(valid_categories.items())[:300]

        prompt = f"""You are an e-commerce product categorization expert.
Classify each product search query into the most specific (deepest) category possible.

Available categories (ID -> hierarchy path):
{json.dumps({cid: path for cid, path in cat_entries}, ensure_ascii=False)}

Queries to classify (by index):
{json.dumps({str(i): q for i, q in enumerate(queries)}, ensure_ascii=False)}

For each query, return the most specific matching category_id and your confidence (0.0-1.0).
Rules:
- Only use category IDs from the provided list.
- Prefer deeper (more specific) categories over shallow ones.
- If uncertain, still provide the best match but with a lower confidence score.
- Do NOT invent category IDs that are not in the list."""
        return prompt

    def classify_batch(
        self,
        queries: List[str],
        valid_category_ids: List[str],
        category_tree_info: Dict[str, dict],
    ) -> List[Tuple[int, str, float]]:
        """Phân loại 1 batch queries qua Gemini.

        Returns
        -------
        list of (index_in_batch, category_id, confidence)
        """
        self._rate_limit()

        valid_cat_map = {
            cid: category_tree_info.get(cid, {}).get('path', cid)
            for cid in valid_category_ids[:300]
        }

        prompt = self._build_prompt(queries, valid_cat_map)

        try:
            response = self.client.models.generate_content(
                model="gemini-3.1-flash-lite-preview",
                contents=prompt,
                config=self.config,
            )
            set_agentops_llm_usage_from_response(
                response,
                model="gemini-3.1-flash-lite-preview",
                provider="gemini",
            )

            text = getattr(response, "text", "")
            if not text:
                logger.warning("Empty response from Gemini for batch of %d queries", len(queries))
                return []

            data = json.loads(text)
            results = []
            valid_set = set(valid_category_ids)

            for item in data.get("classifications", []):
                idx = item.get("index", 0)
                cid = str(item.get("category_id", ""))
                conf = float(item.get("confidence", 0.0))

                if cid in valid_set and conf >= self.score_threshold:
                    results.append((idx, cid, conf))

            return results

        except json.JSONDecodeError as e:
            logger.error("JSON decode error from Gemini: %s", e)
            return []
        except Exception:
            logger.exception("LLM fallback classification failed for batch of %d queries", len(queries))
            return []

    def process_unmatched(
        self,
        unmatched: List[Dict],
        all_category_ids: List[str],
        category_tree_info: Dict[str, dict],
        progress_callback=None,
    ) -> List[Dict]:
        """Xử lý tất cả unmatched samples theo batch.

        Parameters
        ----------
        unmatched : list[dict]
            Mỗi dict có ít nhất: {"title", "desc_snippet", "full_text"}
        all_category_ids : list[str]
            Danh sách tất cả category IDs hợp lệ.
        category_tree_info : dict
            Map category_id -> {path, depth, parent_id, ...}
        progress_callback : callable or None
            Gọi với (processed, total) sau mỗi batch.

        Returns
        -------
        list[dict] — các mẫu đã được LLM phân loại thành công
        """
        new_matches = []
        total = len(unmatched)

        for start in range(0, total, self.batch_size):
            batch = unmatched[start:start + self.batch_size]
            queries = [item.get("full_text", item.get("title", "")) for item in batch]

            results = self.classify_batch(queries, all_category_ids, category_tree_info)

            for idx, cid, conf in results:
                if idx < len(batch):
                    new_matches.append({
                        **batch[idx],
                        "category_id": cid,
                        "category_path": category_tree_info.get(cid, {}).get("path", ""),
                        "category_depth": category_tree_info.get(cid, {}).get("depth", 0),
                        "match_source": "llm_fallback",
                        "confidence": conf,
                    })

            if progress_callback:
                progress_callback(min(start + self.batch_size, total), total)

        return new_matches
