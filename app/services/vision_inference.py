import io
import os
import torch
import torch.nn as nn
import torchvision.transforms as transforms
from torchvision.models import mobilenet_v3_large, MobileNet_V3_Large_Weights
from PIL import Image, ImageOps
import json
import numpy as np
import onnxruntime as ort
from pathlib import Path

# Dictionary holding your global loaded model
ml_models = {}
vision_state = {
    "species_session": None,
    "species_labels": {}
}

WEIGHTS_DIR = Path(__file__).resolve().parent.parent.parent / "ml_weights"
CONFIDENCE_THRESHOLD = 0.65




IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

vision_state = {
    "species_session": None,
    "species_labels": {},
    "disease_session": None,
    "disease_labels": {},
}

# Actionable treatment plans mapped to the 6 universal disease classes
DISEASE_TREATMENTS = {
    "Healthy": {
        "severity": "none",
        "summary": "Leaves look vibrant with no visible pathogens or stress.",
        "treatment": "Continue standard watering and nutrition schedule."
    },
    "Fungal_Leaf_Spot": {
        "severity": "moderate",
        "summary": "Fungal leaf spots detected (likely due to excess leaf moisture or low airflow).",
        "treatment": "Prune heavily spotted leaves with sterile scissors, avoid misting leaves, and apply copper fungicide or diluted Neem oil every 5 days."
    },
    "Bacterial_Spot_Blight": {
        "severity": "high",
        "summary": "Water-soaked bacterial lesions or blight detected.",
        "treatment": "Isolate the plant immediately to prevent spreading. Remove infected foliage, water only at the soil base, and apply a copper-based bactericide."
    },
    "Leaf_Mold_Mildew": {
        "severity": "moderate",
        "summary": "Powdery mildew or foliar mold growth detected due to high humidity and stagnant air.",
        "treatment": "Wipe leaves gently with a damp cloth, increase room ventilation, and spray with a potassium bicarbonate or Neem oil solution."
    },
    "Spider_Mites_Pest": {
        "severity": "high",
        "summary": "Stippling and pest damage consistent with spider mites or sap-sucking insects.",
        "treatment": "Rinse foliage thoroughly, wipe undersides of leaves, and apply Neem oil or insecticidal soap every 3 days for two weeks."
    },
    "Yellowing_Nutrient_Stress": {
        "severity": "moderate",
        "summary": "Foliar chlorosis (yellowing) detected, indicating overwatering or nitrogen/iron deficiency.",
        "treatment": "Check top 2 inches of soil before watering again. If soil is dry and roots are healthy, apply half-strength balanced NPK fertilizer on the next cycle."
    }
}
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def init_species_model(
    onnx_path: Path = WEIGHTS_DIR / "mobilenetv3_45_best.onnx",
    labels_path: Path = WEIGHTS_DIR / "labels_45.json",
):
    """Loads your trained 47-class ONNX species model into memory at startup."""
    if not os.path.exists(onnx_path) or not os.path.exists(labels_path):
        print(f"WARNING: {onnx_path} or {labels_path} not found!")
        return

    sess_options = ort.SessionOptions()
    sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

    vision_state["species_session"] = ort.InferenceSession(
        str(onnx_path),
        sess_options=sess_options,
        providers=["CPUExecutionProvider"],
    )
    with open(labels_path, "r", encoding="utf-8") as f:
        vision_state["species_labels"] = json.load(f)
    print(f"Model 1 (47-Class Species ONNX) loaded successfully ({len(vision_state['species_labels'])} classes)!")


def predict_plant_species(image_bytes: bytes, model: nn.Module) -> dict:
    """Runs inference on raw image bytes and returns Top-3 candidates."""
    transform = transforms.Compose([
        transforms.Resize((224, 224)),
        transforms.ToTensor(),
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225])
    ])

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    tensor = transform(image).unsqueeze(0).to(DEVICE)

    # Use inference_mode() for faster execution and lower memory usage
    with torch.inference_mode():
        outputs = model(tensor)
        probabilities = torch.nn.functional.softmax(outputs[0], dim=0)

    # Extract Top-k (up to 3, or fewer if you have fewer classes)
    k = min(3, len(CLASS_MAPPING))
    top_probs, top_indices = torch.topk(probabilities, k=k)

    candidates = []
    for prob, idx in zip(top_probs, top_indices):
        plant_info = CLASS_MAPPING[int(idx)]
        candidates.append({
            "species_id": plant_info["species_id"],
            "common_name": plant_info["common"],
            "scientific_name": plant_info["scientific"],
            "confidence": round(float(prob), 4),
            "required_user_inputs": ["height_cm", "pot_size_inches"]
        })

    if candidates[0]["confidence"] >= CONFIDENCE_THRESHOLD:
        return {"status": "confirmed", "candidates": [candidates[0]]}
    else:
        return {"status": "ambiguous", "candidates": candidates}




def softmax(x: np.ndarray) -> np.ndarray:
    e_x = np.exp(x - np.max(x))
    return e_x / e_x.sum(axis=-1, keepdims=True)


def preprocess_image(image_bytes: bytes) -> tuple[np.ndarray, float]:
    """224x224 preprocessing (PyTorch match) + EXIF rotation fix + canopy greenness ratio."""
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGB")

    # 1. Resize the shortest edge to 256 while maintaining aspect ratio
    w, h = image.size
    if w < h:
        new_w = 256
        new_h = int(256 * h / w)
    else:
        new_h = 256
        new_w = int(256 * w / h)

    # Use Image.Resampling.BILINEAR for newer PIL versions
    image = image.resize((new_w, new_h), getattr(Image, 'Resampling', Image).BILINEAR)

    # 2. CenterCrop to 224x224
    left = (new_w - 224) / 2
    top = (new_h - 224) / 2
    right = (new_w + 224) / 2
    bottom = (new_h + 224) / 2
    image = image.crop((left, top, right, bottom))

    # Convert to array
    img_array = np.array(image, dtype=np.float32) / 255.0

    # Greenness Mask (unchanged)
    r, g, b = img_array[:, :, 0], img_array[:, :, 1], img_array[:, :, 2]
    green_mask = (g > r * 1.05) & (g > b * 1.05) & (g > 0.15)
    greenness_score = round(float(np.mean(green_mask)) * 100, 1)

    # 3. Normalize and format for ONNX
    norm_array = (img_array - IMAGENET_MEAN) / IMAGENET_STD
    tensor = np.transpose(norm_array, (2, 0, 1))[np.newaxis, ...]

    return tensor, greenness_score


def run_species_inference(image_bytes: bytes) -> list[dict]:
    """Runs ONNX inference using your trained 47-class species_mobilenetv3.onnx."""
    session = vision_state.get("species_session")
    id2label = vision_state.get("species_labels")
    if session is None or not id2label:
        raise RuntimeError("Species ONNX model is not loaded in vision_state.")

    input_tensor, _ = preprocess_image(image_bytes)
    input_name = session.get_inputs()[0].name
    output_name = session.get_outputs()[0].name
    logits = session.run([output_name], {input_name: input_tensor})[0][0]
    probs = softmax(logits)

    top_indices = np.argsort(probs)[::-1][:3]
    results = []
    for idx in top_indices:
        label_entry = id2label[str(int(idx))]
        # Handles both string labels ("sp_monstera_del") and dict labels
        species_id = label_entry["species_id"] if isinstance(label_entry, dict) else label_entry
        results.append({
            "species_id": species_id,
            "confidence": round(float(probs[idx]), 4),
        })
    return results


def load_onnx_bundle(onnx_path: str, labels_path: str) -> dict:
    """Loads an ONNX Runtime session and its corresponding JSON label map."""
    sess_options = ort.SessionOptions()
    sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    session = ort.InferenceSession(
        onnx_path,
        sess_options=sess_options,
        providers=["CPUExecutionProvider"]
    )
    with open(labels_path, "r") as f:
        id2label = json.load(f)
    return {"session": session, "id2label": id2label}

def softmax(x: np.ndarray) -> np.ndarray:
    e_x = np.exp(x - np.max(x))
    return e_x / e_x.sum(axis=-1, keepdims=True)




def disease_inference(image_bytes: bytes, species_id_or_bundle=None) -> dict:
    """
    Runs ONNX inference for leaf disease detection using vision_state.
    Works whether passed (image_bytes, plant.species_id) or (image_bytes, bundle).
    """
    if isinstance(species_id_or_bundle, dict) and "session" in species_id_or_bundle:
        session = species_id_or_bundle["session"]
        id2label = species_id_or_bundle["id2label"]
    else:
        session = vision_state.get("disease_session")
        id2label = vision_state.get("disease_labels")
        if not session or not id2label:
            raise RuntimeError("Disease ONNX model is not loaded in vision_state.")

    input_tensor, greenness_score = preprocess_image(image_bytes)
    logits = session.run(["logits"], {"pixel_values": input_tensor})[0][0]
    probs = softmax(logits)

    top_idx = int(np.argmax(probs))
    confidence = round(float(probs[top_idx]), 4)
    raw_condition = id2label[str(top_idx)]

    is_healthy = raw_condition == "Healthy"
    guide = DISEASE_TREATMENTS.get(raw_condition, DISEASE_TREATMENTS["Healthy"])

    # Combine summary + treatment into 'advice' so /diagnose and Flutter receive a complete message
    combined_advice = f"{guide['summary']} {guide['treatment']}".strip()

    return {
        "healthy": is_healthy,
        "condition": raw_condition.replace("_", " "),
        "confidence": confidence,
        "advice": combined_advice,
        "canopy_greenness_pct": greenness_score,
        "severity": guide["severity"],
        "summary": guide["summary"],
        "treatment_plan": guide["treatment"],
    }

def init_disease_model(
    onnx_path: str = "ml_weights/disease_mobilenetv3.onnx",
    labels_path: str = "ml_weights/disease_labels.json",
):
    if not os.path.exists(onnx_path) or not os.path.exists(labels_path):
        print(f"WARNING: {onnx_path} not found yet. Disease checkups will run in fallback mode until placed in ml_weights/.")
        return

    sess_options = ort.SessionOptions()
    sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

    vision_state["disease_session"] = ort.InferenceSession(
        onnx_path,
        sess_options=sess_options,
        providers=["CPUExecutionProvider"],
    )
    with open(labels_path, "r") as f:
        vision_state["disease_labels"] = json.load(f)
    print("Model 2 (Disease ONNX) loaded successfully!")