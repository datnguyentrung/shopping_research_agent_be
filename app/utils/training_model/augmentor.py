"""
augmentor.py
=============
Data augmentation engine cải tiến cho bài toán phân loại sản phẩm.

Thay thế generate_variations() cũ (cắt xén thô bạo) bằng 2 chiến lược:
1. Synonym Replacement — thay từ bằng từ đồng nghĩa (giữ nguyên từ khóa phân loại)
2. Phrase Permutation — hoán vị vị trí các từ (giữ cố định từ đầu/cuối)

Cả 2 chiến lược đều bảo toàn ý nghĩa sản phẩm, không sinh ra rác.
"""

import random
from typing import List

random.seed(42)


class TextAugmentor:
    """Augmentor sử dụng synonym replacement + phrase permutation."""

    def __init__(self, word_synonyms: dict = None, config: dict = None):
        """
        Parameters
        ----------
        word_synonyms : dict
            Map word -> list[synonym] (từ config/category_synonym_dict.json).
        config : dict
            Augmentation config dict với keys:
            - synonym_replacement_rate (float, default 0.3)
            - max_permutations (int, default 3)
            - min_words_for_permutation (int, default 4)
        """
        self.word_synonyms = word_synonyms or {}
        self.config = config or {}
        self.replacement_rate = self.config.get("synonym_replacement_rate", 0.3)
        self.max_permutations = self.config.get("max_permutations", 3)
        self.min_words_for_perm = self.config.get("min_words_for_permutation", 4)

    def synonym_replacement(self, text: str) -> List[str]:
        """Thay thế từng từ bằng synonym. Giữ nguyên vị trí, chỉ đổi từ.

        Ví dụ: "women running shoes" → "ladies running sneakers"
        - "women" → "ladies" (synonym)
        - "running" giữ nguyên (không có synonym phù hợp)
        - "shoes" → "sneakers" (synonym)
        """
        words = text.split()
        if len(words) < 3:
            return []

        results = []
        for i, word in enumerate(words):
            lower = word.lower().strip()
            if lower not in self.word_synonyms:
                continue

            if random.random() > self.replacement_rate:
                continue

            syn = random.choice(self.word_synonyms[lower])
            # Giữ pattern viết hoa
            if word[0].isupper() and not syn[0].isupper():
                syn = syn.capitalize()
            elif word.isupper():
                syn = syn.upper()

            new_words = words[:i] + [syn] + words[i+1:]
            results.append(' '.join(new_words))

        return results

    def phrase_permutation(self, text: str) -> List[str]:
        """Hoán vị các từ ở giữa (giữ cố định từ đầu và từ cuối).

        Ví dụ: "black leather running shoes for women"
        → "black running leather shoes for women" (shuffle "leather running")

        Từ đầu ("black") và cuối ("women") giữ nguyên để không mất ngữ cảnh.
        """
        words = text.split()
        if len(words) < self.min_words_for_perm:
            return []

        # Giữ cố định 2 từ đầu và 2 từ cuối, shuffle phần giữa
        head = words[:2]
        tail = words[-2:] if len(words) > 4 else words[-1:]
        middle = words[len(head):len(words) - len(tail)]

        if len(middle) <= 1:
            return []

        results = []
        seen = set()

        for _ in range(min(self.max_permutations, max(1, len(middle) * 2))):
            shuffled = middle.copy()
            random.shuffle(shuffled)
            result = head + shuffled + tail
            result_str = ' '.join(result)

            if result_str not in seen and result_str != text:
                seen.add(result_str)
                results.append(result_str)

            if len(results) >= self.max_permutations:
                break

        return results

    def generate_variations(self, title: str) -> List[str]:
        """Tạo biến thể augment cho 1 title.

        Kết hợp: synonym replacement + phrase permutation.
        Không dùng cắt xén thô bạo như generate_variations() cũ.
        """
        variants = [title]

        # Strategy 1: Synonym replacement (tạo nhiều biến thể)
        syn_variants = self.synonym_replacement(title)
        variants.extend(syn_variants)

        # Strategy 2: Permutation trên text gốc
        perm_variants = self.phrase_permutation(title)
        variants.extend(perm_variants)

        # Strategy 3: Permutation trên synonym variants (tạo thêm variation)
        for sv in syn_variants[:2]:
            perm_of_syn = self.phrase_permutation(sv)
            variants.extend(perm_of_syn)

        # Filter: tối thiểu 3 từ, deduplicate
        seen = set()
        result = []
        for v in variants:
            v = v.strip()
            if v and len(v.split()) >= 3 and v not in seen:
                seen.add(v)
                result.append(v)

        return result

    def make_synonym_combos(self, phrases: List[str]) -> List[str]:
        """Giữ nguyên logic combo cũ — kết hợp 2 keyword phrases thành 1."""
        combos = []
        multi = [p for p in phrases if len(p.split()) >= 2]
        for i in range(len(multi)):
            for j in range(i + 1, min(i + 4, len(multi))):
                combo = f"{multi[i]} {multi[j]}"
                if 3 <= len(combo.split()) <= 10:
                    combos.append(combo)
        return combos
