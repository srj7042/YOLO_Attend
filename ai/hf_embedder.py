import numpy as np

# Global cached Hugging Face model and processor instances
_hf_processor = None
_hf_model = None
_hf_init_attempted = False

MODEL_NAME = "google/vit-base-patch16-224"


def _init_hf_model():
    """Lazy initialize Hugging Face Vision Transformer model and feature processor."""
    global _hf_processor, _hf_model, _hf_init_attempted
    if _hf_init_attempted:
        return _hf_model is not None

    _hf_init_attempted = True
    try:
        import torch
        from transformers import AutoImageProcessor, AutoModel
        from PIL import Image

        print(f"[HF] Initializing Hugging Face model: {MODEL_NAME}")
        _hf_processor = AutoImageProcessor.from_pretrained(MODEL_NAME)
        _hf_model = AutoModel.from_pretrained(MODEL_NAME)
        _hf_model.eval()
        print("[HF] Hugging Face Vision Transformer successfully loaded!")
        return True
    except Exception as e:
        print(f"[HF-WARN] Hugging Face model initialization bypassed: {e}")
        _hf_processor = None
        _hf_model = None
        return False


def get_hf_face_embedding(face_crop):
    """
    Extract a normalized high-precision biometric embedding vector from a face crop
    using Hugging Face Vision Transformer (ViT) representation.

    Args:
        face_crop (np.ndarray): BGR image patch of localized face.

    Returns:
        list[float] | None: L2-normalized feature embedding vector or None on failure.
    """
    if face_crop is None or not isinstance(face_crop, np.ndarray) or face_crop.size == 0:
        return None

    if not _init_hf_model():
        return None

    try:
        import torch
        import cv2
        from PIL import Image

        # Convert BGR (OpenCV) to RGB (PIL/Transformers)
        rgb_crop = cv2.cvtColor(face_crop, cv2.COLOR_BGR2RGB)
        pil_image = Image.fromarray(rgb_crop)

        # Preprocess image and generate tensor input
        inputs = _hf_processor(images=pil_image, return_tensors="pt")

        with torch.no_grad():
            outputs = _hf_model(**inputs)
            # Pool features: use CLS token embedding or mean pooling over sequence length
            if hasattr(outputs, 'pooler_output') and outputs.pooler_output is not None:
                embeddings = outputs.pooler_output[0].cpu().numpy()
            else:
                embeddings = outputs.last_hidden_state[0, 0, :].cpu().numpy()

        # L2 Normalization
        norm = np.linalg.norm(embeddings)
        if norm > 0:
            embeddings = embeddings / norm

        return embeddings.tolist()

    except Exception as e:
        print(f"[HF-ERR] Error extracting Hugging Face embedding: {e}")
        return None


def preload_hf_model():
    """Utility to trigger pre-download and caching of Hugging Face weights."""
    return _init_hf_model()
