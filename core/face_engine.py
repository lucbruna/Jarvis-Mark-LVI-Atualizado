"""
core/face_engine.py - Local face enrollment and recognition for Jarvis.

Uses OpenCV (LBPH) so it works offline with no extra model downloads beyond
what opencv ships. Data is stored under config/faces/:
  - config/faces/<name>/*.png    enrolled samples
  - config/faces/model.yml       trained LBPH model
  - config/faces/labels.json     id -> name mapping

This is deliberately simple and auditable: no cloud, no hidden uploads.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Callable, Optional

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

ROOT = Path(__file__).resolve().parent.parent
FACES_DIR = ROOT / "config" / "faces"
MODEL_PATH = FACES_DIR / "model.yml"
LABELS_PATH = FACES_DIR / "labels.json"
CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml" if cv2 else None


def available() -> bool:
    return cv2 is not None and np is not None and CASCADE_PATH is not None and Path(CASCADE_PATH).exists()


def _open_camera(camera_index: int = 0):
    """DirectShow first: the default backend opens this machine's camera but
    delivers no frames (measured), while DSHOW delivers at once. Other
    platforms simply fail the DSHOW open and fall through to the default."""
    cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(camera_index)
    return cap


def _ensure_dirs() -> None:
    FACES_DIR.mkdir(parents=True, exist_ok=True)


def _load_labels() -> dict[str, str]:
    if not LABELS_PATH.exists():
        return {}
    try:
        return json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_labels(labels: dict[str, str]) -> None:
    _ensure_dirs()
    LABELS_PATH.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")


def _get_cascade():
    if not available():
        raise RuntimeError("OpenCV/haar cascade not available")
    return cv2.CascadeClassifier(str(CASCADE_PATH))


def detect_faces(gray):
    cascade = _get_cascade()
    faces = cascade.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=5, minSize=(80, 80))
    return faces


def enroll_from_camera(name: str, samples: int = 20, camera_index: int = 0, on_progress: Optional[Callable[[int, int], None]] = None) -> dict:
    """Capture face samples from webcam and train/update the LBPH model."""
    if not available():
        return {"ok": False, "error": "OpenCV not available. Install opencv-python."}
    name = "".join(c for c in (name or "").strip() if c.isalnum() or c in ("-", "_", " ")).strip()
    if not name:
        return {"ok": False, "error": "Invalid name."}
    _ensure_dirs()
    person_dir = FACES_DIR / name
    person_dir.mkdir(parents=True, exist_ok=True)

    cap = _open_camera(camera_index)
    if not cap.isOpened():
        return {"ok": False, "error": f"Could not open camera {camera_index}."}

    count = 0
    last_save = 0.0
    try:
        while count < samples:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = detect_faces(gray)
            for (x, y, w, h) in faces:
                now = time.time()
                if now - last_save < 0.25:
                    continue
                roi = gray[y:y+h, x:x+w]
                roi = cv2.resize(roi, (200, 200))
                out = person_dir / f"{int(now*1000)}_{count}.png"
                cv2.imwrite(str(out), roi)
                count += 1
                last_save = now
                if on_progress:
                    on_progress(count, samples)
                break
            # small delay so UI/camera stays responsive
            if cv2.waitKey(1) & 0xFF == 27:
                break
    finally:
        cap.release()
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass

    if count == 0:
        return {"ok": False, "error": "No face detected. Check lighting/camera."}

    train_result = train_model()
    train_result.update({"ok": True, "name": name, "samples_captured": count, "dir": str(person_dir)})
    return train_result


def train_model() -> dict:
    """Train LBPH model from all enrolled samples."""
    if not available():
        return {"ok": False, "error": "OpenCV not available."}
    _ensure_dirs()
    labels = {}
    images = []
    y = []
    label_id = 0
    for person_dir in sorted([p for p in FACES_DIR.iterdir() if p.is_dir()]):
        names = list(person_dir.glob("*.png")) + list(person_dir.glob("*.jpg"))
        if not names:
            continue
        labels[str(label_id)] = person_dir.name
        for img_path in names:
            img = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            img = cv2.resize(img, (200, 200))
            images.append(img)
            y.append(label_id)
        label_id += 1

    if not images:
        return {"ok": False, "error": "No enrolled face samples found."}

    recognizer = cv2.face.LBPHFaceRecognizer_create(radius=1, neighbors=8, grid_x=8, grid_y=8)
    recognizer.train(images, np.array(y))
    recognizer.write(str(MODEL_PATH))
    _save_labels(labels)
    return {"ok": True, "trained_people": len(labels), "samples": len(images), "model": str(MODEL_PATH)}


def recognize_from_camera(camera_index: int = 0, timeout_s: float = 8.0, threshold: float = 70.0) -> dict:
    """Try to recognize a face from camera within timeout. Lower LBPH confidence is better."""
    if not available():
        return {"ok": False, "error": "OpenCV not available."}
    if not MODEL_PATH.exists() or not LABELS_PATH.exists():
        return {"ok": False, "error": "No trained face model. Enroll a face first."}

    labels = _load_labels()
    recognizer = cv2.face.LBPHFaceRecognizer_create()
    recognizer.read(str(MODEL_PATH))

    cap = _open_camera(camera_index)
    if not cap.isOpened():
        return {"ok": False, "error": f"Could not open camera {camera_index}."}

    deadline = time.time() + timeout_s
    best = None
    try:
        while time.time() < deadline:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = detect_faces(gray)
            for (x, y, w, h) in faces:
                roi = cv2.resize(gray[y:y+h, x:x+w], (200, 200))
                label_id, confidence = recognizer.predict(roi)
                name = labels.get(str(label_id), "unknown")
                match = confidence <= threshold
                candidate = {"name": name, "confidence": float(confidence), "match": match, "box": [int(x), int(y), int(w), int(h)]}
                if best is None or confidence < best["confidence"]:
                    best = candidate
                if match:
                    return {"ok": True, "recognized": True, **candidate}
            if cv2.waitKey(1) & 0xFF == 27:
                break
    finally:
        cap.release()
        try:
            cv2.destroyAllWindows()
        except Exception:
            pass

    if best:
        return {"ok": True, "recognized": False, "best": best, "threshold": threshold}
    return {"ok": True, "recognized": False, "error": "No face detected."}


def list_enrolled() -> dict:
    _ensure_dirs()
    people = []
    for p in sorted([d for d in FACES_DIR.iterdir() if d.is_dir()]):
        samples = len(list(p.glob('*.png'))) + len(list(p.glob('*.jpg')))
        people.append({"name": p.name, "samples": samples})
    return {"ok": True, "people": people, "model_exists": MODEL_PATH.exists()}
