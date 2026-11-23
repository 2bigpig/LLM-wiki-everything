"""重型依赖按任务加载，stdout 只输出 JSON，模型日志定向到 stderr。"""

import contextlib
import json
import sys

from wiki_app.config import get_settings
from wiki_app.integrations.storage import storage_path


def create_asr_model():
    """复用已准备的CPU INT8缓存；每次任务退出后释放模型内存。"""
    from wiki_app.asr import SenseVoiceASR

    return SenseVoiceASR()


def transcribe(key: str) -> dict:
    model = create_asr_model()
    return model.transcribe(storage_path(key))


def create_ocr_engine():
    """下载与推理复用YAML指定的检测/识别模型；默认v6 small，不隐式加载版面模型。"""
    from paddleocr import PaddleOCR

    settings = get_settings()
    return PaddleOCR(
        device="gpu:0" if settings.inference_device == "cuda" else "cpu",
        text_detection_model_name=settings.ocr_detection_model,
        text_recognition_model_name=settings.ocr_recognition_model,
        use_doc_orientation_classify=settings.ocr_doc_orientation,
        use_doc_unwarping=settings.ocr_doc_unwarping,
        use_textline_orientation=settings.ocr_textline_orientation,
    )


def ocr(key: str) -> dict:
    engine = create_ocr_engine()
    segments = []
    for prediction in engine.predict(str(storage_path(key))):
        raw = prediction.json
        if callable(raw):
            raw = raw()
        if isinstance(raw, str):
            raw = json.loads(raw)
        data = raw.get("res", raw)
        texts, boxes, scores = (
            data.get("rec_texts", []),
            data.get("rec_polys", []),
            data.get("rec_scores", []),
        )
        for index, value in enumerate(texts):
            if value.strip():
                box = boxes[index] if index < len(boxes) else None
                segments.append(
                    {
                        "text": value,
                        "bbox": box.tolist() if hasattr(box, "tolist") else box,
                        "confidence": float(scores[index]) if index < len(scores) else None,
                    }
                )
    settings = get_settings()
    return {"segments": segments,
            "model": f"{settings.ocr_detection_model}+{settings.ocr_recognition_model}"}


if __name__ == "__main__":
    kind, key = sys.argv[1:]
    with contextlib.redirect_stdout(sys.stderr):
        result = ocr(key) if kind == "ocr" else transcribe(key)
    print(json.dumps(result, ensure_ascii=False))
