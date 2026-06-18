# file: app/tools/query_category_classifier_tool.py
import os
import joblib
import torch
from transformers import AutoTokenizer, AutoModelForSequenceClassification

MODEL_PATH = r'D:\Thuc_tap_MB\models\query_category_classifier_v4\query_category_classifier'

# Khai báo các biến global nhưng chưa khởi tạo
tokenizer = None
model = None
device = None
label_encoder = None


def init_classifier_model():
    """Hàm này sẽ được gọi 1 lần duy nhất khi khởi động FastAPI"""
    global tokenizer, model, device, label_encoder

    print("⏳ Đang thức tỉnh AI Classifier, đợi chút...")

    try:
        tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH)
        model = AutoModelForSequenceClassification.from_pretrained(MODEL_PATH)
    except Exception as e:
        print(f"❌ Lỗi tải mô hình. Bạn kiểm tra lại đường dẫn {MODEL_PATH} nhé!")
        print(f"Chi tiết: {e}")
        raise e  # Dừng app nếu không load được model

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.to(device)
    model.eval()  # Đặt models vào chế độ đánh giá (inference mode)

    label_encoder_path = os.path.join(MODEL_PATH, "label_encoder.joblib")
    try:
        with open(label_encoder_path, 'rb') as f:
            label_encoder = joblib.load(f)
    except FileNotFoundError:
        label_encoder = None
        print("⚠️ Chú ý: Không tìm thấy file label_encoder.pkl. Sẽ trả về ID nội bộ thay vì ID gốc.")

    print(f"✅ Tải thành công Classifier! Đang chạy trên: {device}")


def classify_keyword_topk(text: str, k: int = 3):
    """Hàm nhận text và trả về Top K danh mục dự đoán cùng độ tự tin"""
    # Đảm bảo model đã được load
    if model is None or tokenizer is None:
        raise RuntimeError("Model chưa được khởi tạo. Vui lòng kiểm tra lại quá trình startup.")

    inputs = tokenizer(
        text,
        return_tensors="pt",
        truncation=True,
        padding="max_length",
        max_length=128
    ).to(device)

    with torch.no_grad():
        outputs = model(**inputs)
        logits = outputs.logits

    probabilities = torch.sigmoid(logits)
    top_probs, top_indices = torch.topk(probabilities, k=k, dim=1)

    results = []
    for i in range(k):
        pred_internal_id = top_indices[0][i].item()
        conf_score = top_probs[0][i].item()

        if label_encoder:
            final_category_id = label_encoder.inverse_transform([pred_internal_id])[0]
            final_name = model.config.id2label.get(pred_internal_id, "Unknown")
        else:
            final_category_id = model.config.id2label.get(pred_internal_id, pred_internal_id)
            final_name = model.config.id2label.get(pred_internal_id, "Unknown")

        results.append({
            "category_id": final_category_id,
            "category_name": final_name,
            "score": conf_score
        })

    print(f"🔍 Dự đoán Top {k} cho '{text}':")
    for rank, res in enumerate(results, 1):
        print(f"   - Top {rank}: {res['category_name']} (ID: {res['category_id']}, Score: {res['score']:.2%})")

    return results


def classify_keyword_topk_hybrid(text: str, k: int = 3, confidence_threshold: float = 0.3):
    """Hybrid classifier: RoBERTa trước, LLM fallback cho kết quả thấp.

    Parameters
    ----------
    text : str
        Search query cần phân loại.
    k : int
        Số kết quả trả về.
    confidence_threshold : float
        Nếu top-1 score >= threshold → trả luôn kết quả RoBERTa.
        Nếu < threshold → gọi LLM fallback để phân loại lại.

    Returns
    -------
    list[dict] — [{"category_id", "category_name", "score"}, ...]
    """
    # Fast path: RoBERTa
    roberta_results = classify_keyword_topk(text, k=k)

    # Nếu top-1 confidence đủ cao → trả luôn
    if roberta_results and roberta_results[0]["score"] >= confidence_threshold:
        return roberta_results

    # Slow path: LLM fallback
    print(f"⚠️ RoBERTa low confidence ({roberta_results[0]['score']:.2%}). Triggering LLM fallback...")
    try:
        from app.utils.training_model.llm_fallback_classifier import LLMFallbackClassifier

        llm = LLMFallbackClassifier(batch_size=1, score_threshold=0.5)

        # Lấy danh sách category hợp lệ từ model
        valid_ids = [str(c) for c in label_encoder.classes_] if label_encoder else []

        # Lấy category tree info
        category_csv = os.path.join(
            os.path.dirname(MODEL_PATH), '..', '..', '..', 'data', 'category.csv'
        )
        cat_tree = {}
        if os.path.exists(category_csv):
            from app.utils.training_model.augment_with_gemini import load_category_tree_for_augment
            cat_tree = load_category_tree_for_augment(category_csv)

        results = llm.classify_batch(
            queries=[text],
            valid_category_ids=valid_ids,
            category_tree_info=cat_tree,
        )

        if results:
            llm_results = []
            for idx, cid, conf in results:
                if label_encoder:
                    pred_internal_id = label_encoder.transform([cid])[0]
                    cat_name = model.config.id2label.get(pred_internal_id, cid)
                else:
                    cat_name = cid
                llm_results.append({
                    "category_id": cid,
                    "category_name": cat_name,
                    "score": conf,
                })
            print(f"🤖 LLM fallback result: {llm_results[0]['category_name']} ({llm_results[0]['score']:.2%})")
            return llm_results[:k]

    except Exception as e:
        print(f"⚠️ LLM fallback failed: {e}")

    # Ultimate fallback: trả RoBERTa result dù confidence thấp
    return roberta_results


# ==========================================
# CÁCH GỌI HÀM MỚI
# ==========================================
# user_input = "I want to buy high-quality trousers for over 1 million VND."
# top_results = classify_keyword_topk(user_input, k=2)
# for rank, res in enumerate(top_results, 1):
#     print(f"Top {rank}: {res['category_name']} ({res['score']:.2%})")


# ==========================================
# 4. CHẠY THỬ VỚI NGƯỜI DÙNG
# ==========================================
if __name__ == "__main__":
    init_classifier_model()
    print(f"✅ Tải thành công! Đang chạy trên: {device}")
    print("-" * 50)

    while True:
        user_input = input("\n🛒 Nhập từ khóa sản phẩm (hoặc gõ 'q' để thoát): ")

        if user_input.lower() in ['q', 'quit', 'exit']:
            print("👋 Tạm biệt!")
            break

        if not user_input.strip():
            continue

        # Gọi hàm dự đoán
        top_results = classify_keyword_topk_hybrid(user_input, k=2)

        print(f"🎯 Kết quả dự đoán:")
        for rank, res in enumerate(top_results, 1):
            category_id = res['category_id']
            category_name = res['category_name']
            score = res['score']
            print(f"   - Nhãn Category ID : {category_id}")
            print(f"   - Tên danh mục: {category_name}")
            print(f"   - Độ tự tin (Score): {score:.2%}")