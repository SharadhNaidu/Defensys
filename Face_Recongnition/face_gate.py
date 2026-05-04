#!/usr/bin/env python3
"""Defensys face-recognition gate controller.

Improvements over v1:
  - CLAHE enhancement for low-light / night operation
  - Face quality gate (min size, blur, brightness) before embedding
  - Lightweight texture-based liveness check (anti-photo-spoof)
  - Multi-frame confirmation — N consecutive matches required before unlock
  - Stricter default threshold (0.35 vs 0.45)
  - Adaptive detection stride (faster when a face is visible)
  - Per-person unlock cooldown
  - Consistent CLAHE in enrollment so stored embeddings match recognition
"""
from __future__ import annotations

import os
os.environ.setdefault("ORT_LOGGING_LEVEL", "3")        # suppress onnxruntime info/warnings
os.environ.setdefault("ONNXRUNTIME_LOG_SEVERITY_LEVEL", "3")

import argparse
import base64
import json
import sys
import time
import threading
import urllib.request
import urllib.error
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import cv2

# Check once at import time whether this OpenCV build has GUI support.
# opencv-python-headless does not — imshow/waitKey will raise cv2.error.
def _check_gui() -> bool:
    # Skip the probe entirely when no display server is available — Qt aborts
    # the process (SIGABRT) on missing DISPLAY rather than raising cv2.error,
    # so we can't catch it. Matters for systemd boot before user login.
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return False
    try:
        cv2.namedWindow("__test__", cv2.WINDOW_NORMAL)
        cv2.destroyWindow("__test__")
        return True
    except cv2.error:
        return False

_GUI_AVAILABLE: bool = _check_gui()


def _imshow(title: str, frame) -> bool:
    """Show frame if GUI is available. Returns False if q pressed or no GUI."""
    if not _GUI_AVAILABLE:
        return True
    cv2.imshow(title, frame)
    return (cv2.waitKey(1) & 0xFF) != ord("q")


def _destroy(window: str) -> None:
    if _GUI_AVAILABLE:
        try:
            cv2.destroyWindow(window)
        except cv2.error:
            pass


def _destroy_all() -> None:
    if _GUI_AVAILABLE:
        try:
            cv2.destroyAllWindows()
        except cv2.error:
            pass
import numpy as np
import onnxruntime as ort

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GATE_SERVICE_URL = os.getenv("GATE_SERVICE_URL", "http://127.0.0.1:5050")
WEBSERVER_URL    = os.getenv("WEBSERVER_URL",    "http://127.0.0.1:8000")

ROOT_DIR           = Path(__file__).resolve().parent
DEFAULT_DB_PATH    = ROOT_DIR / "data" / "face_db.json"
DEFAULT_CAPTURE_DIR= ROOT_DIR / "data" / "known_faces"
MODEL_DIR          = ROOT_DIR / "models"

DETECTOR_PROTO  = MODEL_DIR / "deploy.prototxt"
DETECTOR_MODEL  = MODEL_DIR / "res10_300x300_ssd_iter_140000_fp16.caffemodel"
EMBED_MODEL     = MODEL_DIR / "face_recognition_sface.onnx"

MODEL_SOURCES = {
    DETECTOR_PROTO:  "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/dnn/face_detector/deploy.prototxt",
    DETECTOR_MODEL:  "https://github.com/opencv/opencv_3rdparty/raw/dnn_samples_face_detector_20180205_fp16/res10_300x300_ssd_iter_140000_fp16.caffemodel",
    EMBED_MODEL:     "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}

WEBSERVER_UPLOADS = ROOT_DIR.parent / "webserver" / "uploads"

# ---------------------------------------------------------------------------
# Model download
# ---------------------------------------------------------------------------

def download_if_missing(dest: Path, url: str) -> None:
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"[Models] Downloading {dest.name} ...")
    urllib.request.urlretrieve(url, dest)
    print(f"[Models] Saved {dest.name}")


def ensure_models() -> None:
    for path, url in MODEL_SOURCES.items():
        download_if_missing(path, url)


# ---------------------------------------------------------------------------
# Image Enhancement — CLAHE on LAB L-channel
# ---------------------------------------------------------------------------

class FaceEnhancer:
    """Applies CLAHE contrast enhancement for consistent lighting.

    Used on every frame before detection AND before embedding so that stored
    encodings and live frames are always produced under the same pipeline.
    This is critical for night / variable-light reliability.
    """

    def __init__(self, clip_limit: float = 3.0, tile_size: int = 8) -> None:
        self._clahe = cv2.createCLAHE(
            clipLimit=clip_limit,
            tileGridSize=(tile_size, tile_size),
        )

    def enhance(self, bgr: np.ndarray) -> np.ndarray:
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)
        lab_eq = cv2.merge((self._clahe.apply(l), a, b))
        return cv2.cvtColor(lab_eq, cv2.COLOR_LAB2BGR)


_ENHANCER: Optional[FaceEnhancer] = None


def get_enhancer() -> FaceEnhancer:
    global _ENHANCER
    if _ENHANCER is None:
        _ENHANCER = FaceEnhancer()
    return _ENHANCER


# ---------------------------------------------------------------------------
# Face Quality Gate
# ---------------------------------------------------------------------------

def check_face_quality(
    face_roi: np.ndarray,
    min_size: int = 80,
    blur_threshold: float = 30.0,
    brightness_threshold: float = 15.0,
) -> Tuple[bool, str]:
    """Reject face crops that are too small, blurry, or too dark.

    Running ONNX inference on a 20x20 or motion-blurred crop just adds
    noise to the match scores. Gate it out early and cheaply.
    """
    h, w = face_roi.shape[:2]
    if w < min_size or h < min_size:
        return False, f"small({w}x{h})"

    gray = cv2.cvtColor(face_roi, cv2.COLOR_BGR2GRAY)

    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if blur < blur_threshold:
        return False, f"blurry({blur:.0f})"

    brightness = float(np.mean(gray))
    if brightness < brightness_threshold:
        return False, f"dark({brightness:.0f})"

    return True, "ok"


# ---------------------------------------------------------------------------
# Liveness Check — texture-based anti-photo-spoof
# ---------------------------------------------------------------------------

def check_liveness(
    face_roi: np.ndarray,
    threshold: float = 40.0,
) -> Tuple[bool, float]:
    """Lightweight liveness detection to reject printed-photo attacks.

    Real faces have complex 3D micro-texture; flat printed photos or screens
    have lower high-frequency energy and more uniform local regions.

    Score = weighted sum of global Laplacian variance + mean local patch variance.
    Higher score → more likely a real face.

    In very dark conditions (mean brightness < 35) we skip this check because
    low-light images inherently have low texture and would falsely fail.

    Tune --liveness-threshold: lower (e.g. 25) = more permissive, fewer false
    rejections; higher (e.g. 80) = stricter, fewer photo spoofs allowed through.
    """
    face_small = cv2.resize(face_roi, (64, 64))
    gray = cv2.cvtColor(face_small, cv2.COLOR_BGR2GRAY)  # uint8

    # Skip in very dark scenes — liveness is unreliable there
    if float(np.mean(gray)) < 35:
        return True, 999.0

    # Laplacian on uint8→float64: supported on all platforms including ARM
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    gray_f  = gray.astype(np.float64)

    # Local patch variance — catches uniformly-printed backgrounds
    tile = 16
    local_vars: List[float] = []
    for y in range(0, 64, tile):
        for x in range(0, 64, tile):
            patch = gray_f[y : y + tile, x : x + tile]
            local_vars.append(float(np.var(patch)))

    score = lap_var * 0.6 + float(np.mean(local_vars)) * 0.4
    return score >= threshold, score


# ---------------------------------------------------------------------------
# Multi-frame Confirmation Tracker
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Blink Detector — anti-photo/anti-phone-screen liveness
# ---------------------------------------------------------------------------

class BlinkDetector:
    """Requires the person to blink before the gate opens.

    Detects blinks by tracking the local contrast in the estimated eye region
    of the face bounding box.  When eyes are open the region has high contrast
    (iris, pupil, whites, eyelashes).  When eyes close, contrast drops as a
    uniform eyelid covers the area.

    Why this beats texture-only liveness:
    - A printed photo never blinks → permanently blocked.
    - A phone/tablet showing a static image never blinks → permanently blocked.
    - A short video clip would need to contain an actual blink AND the attacker
      would need to time it to exactly the recognition window — very hard in practice.

    Limitations:
    - A carefully recorded video replay with a blink can theoretically pass.
      For that threat model, combine with a depth camera or challenge-response.
    """

    _HISTORY_LEN = 14

    def __init__(self, blinks_required: int = 1) -> None:
        self.blinks_required = blinks_required
        self._history: List[float] = []
        self._in_blink: bool = False
        self._count: int = 0

    def _eye_contrast(self, face_roi: np.ndarray) -> float:
        """Laplacian variance of the estimated eye-region crop."""
        h, w = face_roi.shape[:2]
        # Eyes sit in the upper-middle zone of a face bounding box
        y1, y2 = int(h * 0.25), int(h * 0.58)
        x1, x2 = int(w * 0.18), int(w * 0.82)
        if y2 - y1 < 5 or x2 - x1 < 5:
            return 0.0
        gray = cv2.cvtColor(face_roi[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())

    def update(self, face_roi: np.ndarray) -> bool:
        """Feed the current face ROI.  Returns True once blinks_required blinks seen."""
        contrast = self._eye_contrast(face_roi)
        self._history.append(contrast)
        if len(self._history) > self._HISTORY_LEN:
            self._history.pop(0)

        if len(self._history) >= 5:
            baseline = float(np.median(self._history[:-1]))
            current  = self._history[-1]
            if baseline > 0:
                # Blink: contrast drops to < 65 % of recent baseline
                if current < baseline * 0.65 and not self._in_blink:
                    self._in_blink = True
                # Recovery: contrast returns to > 80 % of baseline
                elif current > baseline * 0.80 and self._in_blink:
                    self._count += 1
                    self._in_blink = False

        return self._count >= self.blinks_required

    def reset(self) -> None:
        self._history.clear()
        self._in_blink = False
        self._count = 0

    @property
    def blink_count(self) -> int:
        return self._count


class ConfirmationTracker:
    """Requires N consecutive matching frames before firing the gate.

    This eliminates single-frame false positives (momentary look-alikes,
    glitches, partial occlusions) and makes photo-spoof attacks harder
    since the attacker must hold a match across multiple frames.

    miss_tolerance lets a couple of frames without a detection (e.g. blink,
    motion blur) slide by without resetting the counter.
    """

    def __init__(self, required: int = 3, miss_tolerance: int = 2) -> None:
        self.required      = required
        self.miss_tolerance = miss_tolerance
        self._name: Optional[str] = None
        self._count: int = 0
        self._misses: int = 0

    def update(self, name: Optional[str]) -> Optional[str]:
        """Feed the best match each detection frame.  Returns confirmed name or None."""
        if name and name != "Unknown":
            if name == self._name:
                self._count  += 1
                self._misses  = 0
            else:
                # Different person — restart
                self._name   = name
                self._count  = 1
                self._misses = 0

            if self._count >= self.required:
                self._count = 0   # reset so re-trigger needs N more frames
                return self._name
        else:
            self._misses += 1
            if self._misses > self.miss_tolerance:
                self._name   = None
                self._count  = 0
                self._misses = 0

        return None

    @property
    def progress(self) -> Tuple[Optional[str], int]:
        """(candidate_name, frames_confirmed) for HUD display."""
        return self._name, self._count


# ---------------------------------------------------------------------------
# Face Database
# ---------------------------------------------------------------------------

class FaceDatabase:
    """JSON-backed store of L2-normalised face embeddings per person."""

    def __init__(self, db_path: Path) -> None:
        self.path = db_path
        self.people: List[Dict] = []
        self._load()

    def _load(self) -> None:
        self.people = json.loads(self.path.read_text()) if self.path.exists() else []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.people, indent=2))

    def add_person(self, name: str, encodings: Sequence[Sequence[float]]) -> None:
        encodings_list = [list(map(float, e)) for e in encodings]
        filtered = [p for p in self.people if p["name"].lower() != name.lower()]
        filtered.append({"name": name, "encodings": encodings_list, "updated_at": time.time()})
        self.people = filtered
        self.save()

    def get_known(self) -> Tuple[List[str], np.ndarray]:
        names:   List[str]       = []
        vectors: List[np.ndarray]= []
        for person in self.people:
            for enc in person.get("encodings", []):
                names.append(str(person["name"]))
                vectors.append(np.array(enc, dtype=np.float32))
        if not names:
            return [], np.empty((0, 0), dtype=np.float32)
        return names, np.vstack(vectors).astype(np.float32)


# ---------------------------------------------------------------------------
# Core ML Models
# ---------------------------------------------------------------------------

@dataclass
class Detection:
    left: int
    top:  int
    right:  int
    bottom: int
    confidence: float


class FaceDetector:
    def __init__(
        self,
        proto: Path,
        weights: Path,
        conf_threshold: float = 0.65,
    ) -> None:
        self.net = cv2.dnn.readNetFromCaffe(str(proto), str(weights))
        self.conf_threshold = conf_threshold

    def detect(self, frame: np.ndarray, min_size: int = 40) -> List[Detection]:
        h, w = frame.shape[:2]
        blob = cv2.dnn.blobFromImage(
            frame, 1.0, (300, 300), (104.0, 177.0, 123.0), swapRB=False
        )
        self.net.setInput(blob)
        raw = self.net.forward()
        faces: List[Detection] = []
        for i in range(raw.shape[2]):
            conf = float(raw[0, 0, i, 2])
            if conf < self.conf_threshold:
                continue
            box = raw[0, 0, i, 3:7] * np.array([w, h, w, h])
            l, t, r, b = box.astype(int)
            l, t = max(0, l), max(0, t)
            r, b = min(w, r), min(h, b)
            if r - l < min_size or b - t < min_size:
                continue
            faces.append(Detection(l, t, r, b, conf))
        # Largest face first — primary gate subject
        faces.sort(key=lambda d: (d.right - d.left) * (d.bottom - d.top), reverse=True)
        return faces


class FaceEmbedder:
    def __init__(self, model_path: Path) -> None:
        opts = ort.SessionOptions()
        opts.log_severity_level = 3   # ERROR only — suppress graph/initializer warnings
        self.session   = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def embed(self, face_bgr: np.ndarray) -> Optional[np.ndarray]:
        if face_bgr.size == 0:
            return None
        face = cv2.resize(face_bgr, (112, 112), interpolation=cv2.INTER_AREA)
        face = cv2.cvtColor(face, cv2.COLOR_BGR2RGB).astype(np.float32)
        face = face / 127.5 - 1.0
        face = np.transpose(face, (2, 0, 1))[np.newaxis]
        vec  = self.session.run(None, {self.input_name: face})[0].reshape(-1).astype(np.float32)
        norm = np.linalg.norm(vec)
        return vec / norm if norm else None


_DETECTOR: Optional[FaceDetector] = None
_EMBEDDER: Optional[FaceEmbedder] = None


def get_detector() -> FaceDetector:
    global _DETECTOR
    if _DETECTOR is None:
        ensure_models()
        _DETECTOR = FaceDetector(DETECTOR_PROTO, DETECTOR_MODEL)
    return _DETECTOR


def get_embedder() -> FaceEmbedder:
    global _EMBEDDER
    if _EMBEDDER is None:
        ensure_models()
        _EMBEDDER = FaceEmbedder(EMBED_MODEL)
    return _EMBEDDER


# ---------------------------------------------------------------------------
# Gate Notifier
# ---------------------------------------------------------------------------

class GateNotifier:
    """HTTP client for the gate service — per-person cooldown."""

    def __init__(self) -> None:
        self.service_url  = GATE_SERVICE_URL
        self.webserver_url = WEBSERVER_URL
        self.cooldown      = float(os.getenv("BT_COOLDOWN", "5.0"))
        self._last_sent: Dict[str, float] = {}

    def _send_unlock(self, actor: str) -> Tuple[bool, str]:
        try:
            data = json.dumps({"actor": actor, "reason": "face_recognition"}).encode()
            req  = urllib.request.Request(
                f"{self.service_url}/unlock",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode())
                return result.get("success", False), result.get("response", "")
        except urllib.error.URLError as e:
            return False, f"gate service unreachable: {e}"
        except Exception as e:
            return False, str(e)

    def _log(self, actor: str) -> None:
        try:
            data = json.dumps({"actor": actor, "action": "face_recognition_unlock"}).encode()
            req  = urllib.request.Request(
                f"{self.webserver_url}/api/gate/log",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
        except Exception:
            pass  # Non-critical — gate already opened

    def notify_match(self, name: str) -> None:
        now  = time.time()
        last = self._last_sent.get(name, 0.0)
        if now - last < self.cooldown:
            return
        success, message = self._send_unlock(name)
        if success:
            print(f"[Gate] ✓ Opened for {name} — {message or 'ACK'}")
            self._log(name)
            self._last_sent[name] = now
        else:
            print(f"[Gate] ✗ Failed for {name} — {message}")


# ---------------------------------------------------------------------------
# Surveillance Logger — logs every detected face when mode is ON
# ---------------------------------------------------------------------------

class SurveillanceLogger:
    """Polls webserver for surveillance mode and logs all face detections."""

    def __init__(self) -> None:
        self.webserver_url = WEBSERVER_URL
        self.cooldown_known   = 15.0  # seconds per known person
        self.cooldown_unknown = 8.0   # seconds for unknown bucket
        self._last_sent: Dict[str, float] = {}
        self._enabled = False
        self._stop = False
        t = threading.Thread(target=self._poll_config, daemon=True)
        t.start()

    def _poll_config(self) -> None:
        while not self._stop:
            try:
                req = urllib.request.Request(f"{self.webserver_url}/api/config")
                with urllib.request.urlopen(req, timeout=3) as resp:
                    cfg = json.loads(resp.read().decode())
                    new = bool(cfg.get("surveillance_mode", False))
                    if new != self._enabled:
                        print(f"[Surveillance] Mode {'ENABLED' if new else 'disabled'}")
                    self._enabled = new
            except Exception:
                pass
            time.sleep(5.0)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def log(self, name: str, face_bgr: np.ndarray, confidence: float = 0.0) -> None:
        if not self._enabled:
            return
        now    = time.time()
        bucket = name if name != "Unknown" else "Unknown"
        cd     = self.cooldown_known if bucket != "Unknown" else self.cooldown_unknown
        if now - self._last_sent.get(bucket, 0.0) < cd:
            return

        # JPEG-encode the face crop (resize to max 240px wide for thumbnails)
        h, w = face_bgr.shape[:2]
        if w > 240:
            scale = 240 / w
            face_bgr = cv2.resize(face_bgr, (240, int(h * scale)),
                                  interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", face_bgr, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if not ok:
            return
        b64 = base64.b64encode(buf.tobytes()).decode("ascii")

        try:
            data = json.dumps({
                "name": name,
                "confidence": float(confidence),
                "image_b64": b64,
            }).encode()
            req = urllib.request.Request(
                f"{self.webserver_url}/api/detection/log",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=4)
            self._last_sent[bucket] = now
            print(f"[Surveillance] Logged {name} (conf {confidence:.2f})")
        except Exception as e:
            print(f"[Surveillance] Log failed: {e}")


# ---------------------------------------------------------------------------
# MJPEG Video Stream Server
# ---------------------------------------------------------------------------

_current_frame: Optional[bytes] = None
_frame_lock   = threading.Lock()
_stream_port  = int(os.getenv("STREAM_PORT", "5051"))


class VideoStreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *_): pass

    def do_GET(self):
        if self.path == "/video":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                last_sent = b""
                while True:
                    with _frame_lock:
                        data = _current_frame
                    if data and data is not last_sent:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + data + b"\r\n")
                        last_sent = data
                    time.sleep(0.066)  # cap at ~15fps for remote streaming
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
        else:
            self.send_response(404)
            self.end_headers()


def start_video_server(port: int) -> HTTPServer:
    srv    = HTTPServer(("0.0.0.0", port), VideoStreamHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    print(f"[Stream] http://0.0.0.0:{port}/video")
    return srv


def update_stream_frame(frame: np.ndarray) -> None:
    global _current_frame
    # Resize to max 640px wide to reduce bandwidth over remote tunnels
    h, w = frame.shape[:2]
    if w > 640:
        scale = 640 / w
        frame = cv2.resize(frame, (640, int(h * scale)), interpolation=cv2.INTER_LINEAR)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 60])
    if ok:
        with _frame_lock:
            _current_frame = buf.tobytes()


# ---------------------------------------------------------------------------
# Profile Loading (webserver → recognition)
# ---------------------------------------------------------------------------

def load_webserver_profiles() -> Tuple[List[str], np.ndarray]:
    """Load profiles uploaded via the webserver.

    CLAHE is applied before embedding so stored references match the
    recognition pipeline exactly — critical for cross-condition consistency.
    """
    if not WEBSERVER_UPLOADS.exists():
        return [], np.empty((0, 0), dtype=np.float32)

    enhancer = get_enhancer()
    detector = get_detector()
    embedder = get_embedder()
    names:      List[str]        = []
    embeddings: List[np.ndarray] = []

    for jf in sorted(WEBSERVER_UPLOADS.glob("*.json")):
        try:
            meta = json.loads(jf.read_text())
            pname    = meta.get("profile_name")
            filename = meta.get("stored_filename")
            if not pname or not filename:
                continue
            img_path = WEBSERVER_UPLOADS / filename
            if not img_path.exists():
                continue
            img = cv2.imread(str(img_path))
            if img is None:
                print(f"[Profiles] Cannot read image: {filename}")
                continue

            enhanced = enhancer.enhance(img)
            faces    = detector.detect(enhanced)
            if not faces:
                print(f"[Profiles] No face detected in profile: {pname}")
                continue

            face = faces[0]
            roi  = enhanced[face.top:face.bottom, face.left:face.right]
            vec  = embedder.embed(roi)
            if vec is not None:
                names.append(pname)
                embeddings.append(vec)
                print(f"[Profiles] Loaded: {pname}")
        except Exception as e:
            print(f"[Profiles] Error in {jf.name}: {e}")

    if not embeddings:
        return [], np.empty((0, 0), dtype=np.float32)
    return names, np.vstack(embeddings).astype(np.float32)


# ---------------------------------------------------------------------------
# Enrollment Helpers
# ---------------------------------------------------------------------------

def capture_samples(
    name: str,
    camera_id: int,
    sample_count: int,
    cooldown: float,
    output_dir: Path,
    display: bool,
) -> List[Path]:
    cap = cv2.VideoCapture(camera_id)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open camera {camera_id}")

    enhancer = get_enhancer()
    detector = get_detector()
    output_dir.mkdir(parents=True, exist_ok=True)
    saved:        List[Path] = []
    last_capture: float      = 0.0

    print("Tip: vary your head angle slightly between samples for better coverage.")
    print("Press q to abort.\n")

    try:
        while len(saved) < sample_count:
            ok, frame = cap.read()
            if not ok:
                continue
            enhanced = enhancer.enhance(frame)
            preview  = enhanced.copy()
            faces    = detector.detect(enhanced)
            if faces:
                f0 = faces[0]
                cv2.rectangle(preview, (f0.left, f0.top), (f0.right, f0.bottom), (0, 200, 0), 2)
            cv2.putText(preview, f"Capture {len(saved)+1}/{sample_count}",
                        (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 200, 0), 2)
            if display and not _imshow("enroll", preview):
                break

            now = time.time()
            if now - last_capture >= cooldown and faces:
                p = output_dir / f"{name}_{int(now)}_{len(saved)}.jpg"
                cv2.imwrite(str(p), enhanced)   # save CLAHE-enhanced frame
                saved.append(p)
                last_capture = now
                print(f"  Saved {p.name}")

            if not display:
                pass  # no waitKey needed
    finally:
        cap.release()
        _destroy("enroll")
    return saved


def load_images(paths: Iterable[Path]) -> List[np.ndarray]:
    out: List[np.ndarray] = []
    for p in paths:
        img = cv2.imread(str(p))
        if img is None:
            print(f"WARNING: cannot read {p}")
        else:
            out.append(img)
    return out


def compute_face_encodings(images: Sequence[np.ndarray]) -> List[np.ndarray]:
    """Extract face embeddings using the same CLAHE pipeline as recognition."""
    enhancer = get_enhancer()
    detector = get_detector()
    embedder = get_embedder()
    encodings: List[np.ndarray] = []
    for img in images:
        enhanced = enhancer.enhance(img)
        for det in detector.detect(enhanced):
            roi = enhanced[det.top:det.bottom, det.left:det.right]
            vec = embedder.embed(roi)
            if vec is not None:
                encodings.append(vec)
    return encodings


# ---------------------------------------------------------------------------
# Recognition Helpers
# ---------------------------------------------------------------------------

def _draw_face(
    frame: np.ndarray,
    label: str,
    left: int, top: int, right: int, bottom: int,
    color: Tuple[int, int, int],
) -> None:
    cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
    (tw, _), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
    cv2.rectangle(frame, (left, max(0, top - 22)), (left + tw + 6, top), color, -1)
    cv2.putText(frame, label, (left + 3, max(16, top - 5)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)


def _match(
    face_roi:  np.ndarray,
    embedder:  FaceEmbedder,
    names:     Sequence[str],
    encodings: np.ndarray,
    threshold: float,
) -> Tuple[str, float]:
    """Returns (matched_name_or_Unknown, distance)."""
    vec = embedder.embed(face_roi)
    if vec is None or not len(encodings):
        return "Unknown", 1.0
    scores   = np.dot(encodings, vec)
    best_idx = int(np.argmax(scores))
    dist     = 1.0 - float(scores[best_idx])
    if dist <= threshold:
        return names[best_idx], dist
    return "Unknown", dist


# ---------------------------------------------------------------------------
# Main Recognition Loop  (used by `recognize` command)
# ---------------------------------------------------------------------------

def recognize_live(
    camera_id: int,
    names: Sequence[str],
    encodings: np.ndarray,
    threshold: float,
    resize_ratio: float,
    detection_stride: int,
    preview: bool,
    confirm_frames:      int   = 3,
    liveness_check:      bool  = True,
    liveness_threshold:  float = 40.0,
) -> None:
    cap = cv2.VideoCapture(camera_id)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open camera {camera_id}")

    enhancer = get_enhancer()
    detector = get_detector()
    embedder = get_embedder()
    notifier = GateNotifier()
    tracker  = ConfirmationTracker(required=confirm_frames)

    frame_idx    = 0
    had_face     = False
    last_matches: List[Tuple[str, int, int, int, int, Tuple[int,int,int]]] = []

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue

            small = cv2.resize(frame, (0, 0), fx=resize_ratio, fy=resize_ratio,
                                interpolation=cv2.INTER_AREA) if resize_ratio != 1.0 else frame
            enhanced = enhancer.enhance(small)
            display  = frame.copy()

            # Adaptive stride: run detection faster when a face is being tracked
            stride = max(1, detection_stride - 1) if had_face else detection_stride

            if frame_idx % stride == 0:
                last_matches   = []
                detected_name: Optional[str] = None
                faces = detector.detect(enhanced)
                had_face = bool(faces)

                for i, det in enumerate(faces):
                    roi = enhanced[det.top:det.bottom, det.left:det.right]

                    ok_q, reason = check_face_quality(roi)
                    if not ok_q:
                        continue

                    if liveness_check:
                        live, score = check_liveness(roi, threshold=liveness_threshold)
                        if not live:
                            print(f"[Liveness] Rejected — score {score:.1f} (possible photo)")
                            scale = 1.0 / resize_ratio
                            last_matches.append(("SPOOF?",
                                int(det.left*scale), int(det.top*scale),
                                int(det.right*scale), int(det.bottom*scale),
                                (0, 80, 255)))
                            continue

                    name, dist = _match(roi, embedder, names, encodings, threshold)
                    color = (0, 220, 0) if name != "Unknown" else (0, 0, 200)

                    if name != "Unknown" and detected_name is None:
                        detected_name = name   # use largest qualifying face

                    scale = 1.0 / resize_ratio
                    label = f"{name} {dist:.2f}"
                    last_matches.append((label,
                        int(det.left*scale), int(det.top*scale),
                        int(det.right*scale), int(det.bottom*scale),
                        color))

                confirmed = tracker.update(detected_name)
                if confirmed:
                    notifier.notify_match(confirmed)

            for label, l, t, r, b, col in last_matches:
                _draw_face(display, label, l, t, r, b, col)

            cand, cnt = tracker.progress
            if cand:
                cv2.putText(display, f"Confirming {cand}: {cnt}/{tracker.required}",
                            (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 200, 255), 1)

            if preview and not _imshow("face-gate", display):
                break
            frame_idx += 1

    finally:
        cap.release()
        _destroy("face-gate")


# ---------------------------------------------------------------------------
# Watch Mode  (primary production mode, uses webserver profiles)
# ---------------------------------------------------------------------------

def cmd_watch(args: argparse.Namespace) -> None:
    print("\n" + "=" * 62)
    print("  DEFENSYS — FACE RECOGNITION WATCH MODE")
    print("=" * 62)
    print(f"  Camera     : {args.camera_id}")
    print(f"  Threshold  : {args.threshold}  (cosine distance, lower = stricter)")
    print(f"  Confirm    : {args.confirm} consecutive frames")
    print(f"  Blink gate : {args.blinks} blink(s) required  (0=off)")
    print(f"  Liveness   : {'ON  threshold=' + str(args.liveness_threshold) if args.liveness else 'OFF'}")
    print(f"  Refresh    : every {args.refresh}s")
    print(f"  Stream     : http://0.0.0.0:{_stream_port}/video")
    preview_status = "ON" if (args.preview and _GUI_AVAILABLE) else ("NO GUI (stream only)" if args.preview else "OFF")
    print(f"  Preview    : {preview_status}")
    print("=" * 62 + "\n")

    video_server = start_video_server(_stream_port)
    enhancer     = get_enhancer()

    names, encodings = load_webserver_profiles()
    print(f"[Watch] {len(names)} profile(s) loaded\n")
    if not names:
        print(f"[Watch] No profiles yet — add via webserver at http://localhost:8000")

    cap = cv2.VideoCapture(args.camera_id)
    if not cap.isOpened():
        print(f"[ERROR] Cannot open camera {args.camera_id}")
        video_server.shutdown()
        return

    # Warm up models before the loop
    get_detector()
    get_embedder()

    detector = get_detector()
    embedder = get_embedder()
    notifier = GateNotifier()
    surveillance = SurveillanceLogger()
    tracker  = ConfirmationTracker(required=args.confirm)
    blinker  = BlinkDetector(blinks_required=args.blinks)
    _last_tracked_name: Optional[str] = None  # to reset blinker on person change

    frame_idx    = 0
    last_refresh = time.time()
    resize       = args.resize if args.resize and args.resize > 0 else 1.0
    had_face     = False

    last_matches:    List[Tuple[str, int, int, int, int, Tuple[int,int,int]]] = []
    last_roi:        Optional[np.ndarray] = None  # face ROI for blink update each frame
    gate_flash_until = 0.0

    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue

            now = time.time()

            # ── Periodic profile refresh ─────────────────────────────────
            if now - last_refresh >= args.refresh:
                new_names, new_enc = load_webserver_profiles()
                if new_names:
                    names, encodings = new_names, new_enc
                    print(f"[Watch] Refreshed: {len(names)} profile(s)")
                last_refresh = now

            # ── Preprocess ───────────────────────────────────────────────
            small    = cv2.resize(frame, (0, 0), fx=resize, fy=resize,
                                   interpolation=cv2.INTER_AREA) if resize != 1.0 else frame
            enhanced = enhancer.enhance(small)
            display  = frame.copy()

            # ── Adaptive detection stride ────────────────────────────────
            stride = max(1, args.stride - 1) if had_face else args.stride

            if frame_idx % stride == 0:
                last_matches   = []
                detected_name: Optional[str] = None
                faces = detector.detect(enhanced)
                had_face = bool(faces)
                last_roi = None

                for det in faces:
                    roi = enhanced[det.top:det.bottom, det.left:det.right]

                    # ── Quality gate ──────────────────────────────────────
                    ok_q, reason = check_face_quality(roi)
                    if not ok_q:
                        scale = 1.0 / resize
                        last_matches.append(("?",
                            int(det.left*scale), int(det.top*scale),
                            int(det.right*scale), int(det.bottom*scale),
                            (60, 60, 60)))
                        continue

                    # ── Liveness (texture) gate ───────────────────────────
                    if args.liveness:
                        live, lscore = check_liveness(roi, threshold=args.liveness_threshold)
                        if not live:
                            print(f"[Liveness] Score {lscore:.1f} — possible photo spoof")
                            scale = 1.0 / resize
                            last_matches.append(("SPOOF?",
                                int(det.left*scale), int(det.top*scale),
                                int(det.right*scale), int(det.bottom*scale),
                                (0, 80, 255)))
                            continue

                    # ── Embedding + match ─────────────────────────────────
                    name, dist = _match(roi, embedder, names, encodings, args.threshold)
                    color = (0, 220, 0) if name != "Unknown" else (0, 0, 200)

                    if name != "Unknown" and detected_name is None:
                        detected_name = name
                        last_roi = roi  # save for blink tracking

                    # ── Surveillance: log every face (known + unknown) ───
                    if surveillance.enabled:
                        # Pull crop from original-resolution frame for clarity
                        scale = 1.0 / resize
                        l = max(0, int(det.left * scale))
                        t = max(0, int(det.top * scale))
                        r = min(frame.shape[1], int(det.right * scale))
                        b = min(frame.shape[0], int(det.bottom * scale))
                        if r > l and b > t:
                            full_crop = frame[t:b, l:r]
                            surveillance.log(name, full_crop, dist)

                    scale = 1.0 / resize
                    last_matches.append((f"{name} {dist:.2f}",
                        int(det.left*scale), int(det.top*scale),
                        int(det.right*scale), int(det.bottom*scale),
                        color))

                # ── Blink tracking (every detection frame) ────────────────
                if detected_name and last_roi is not None:
                    # Reset blinker if a different person just appeared
                    if detected_name != _last_tracked_name:
                        blinker.reset()
                        tracker._name  = None
                        tracker._count = 0
                    _last_tracked_name = detected_name
                    blinked_enough = blinker.update(last_roi)
                else:
                    blinked_enough = False
                    if _last_tracked_name is not None and not had_face:
                        blinker.reset()  # person left frame
                        _last_tracked_name = None

                # ── Confirmation: need match + blink ──────────────────────
                confirmed = None
                if blinked_enough or args.blinks == 0:
                    confirmed = tracker.update(detected_name)
                else:
                    tracker.update(None)  # keep miss counter ticking

                if confirmed:
                    notifier.notify_match(confirmed)
                    gate_flash_until = now + 2.0
                    blinker.reset()  # fresh state for next person

            # ── Blink update on NON-detection frames too (smoother tracking)
            elif last_roi is not None and had_face and _last_tracked_name:
                blinker.update(last_roi)

            # ── Draw detection boxes ─────────────────────────────────────
            for label, l, t, r, b, col in last_matches:
                _draw_face(display, label, l, t, r, b, col)

            # ── HUD ──────────────────────────────────────────────────────
            ts = time.strftime("%H:%M:%S")
            cv2.putText(display, f"{ts}  profiles:{len(names)}",
                        (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (180, 180, 180), 1)

            cand, cnt = tracker.progress
            if cand:
                blink_status = f"blinks:{blinker.blink_count}/{args.blinks}" if args.blinks > 0 else ""
                bar = f"[{'#'*cnt}{'.'*(tracker.required-cnt)}] {cand}  {blink_status}"
                bar_color = (0, 200, 255) if blinker.blink_count >= args.blinks else (0, 165, 255)
                cv2.putText(display, bar, (8, display.shape[0] - 10),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.50, bar_color, 1)
                # Prompt user to blink if not done yet
                if args.blinks > 0 and blinker.blink_count < args.blinks:
                    cv2.putText(display, "BLINK TO UNLOCK",
                                (display.shape[1]//2 - 95, display.shape[0] - 30),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 165, 255), 2)

            if now < gate_flash_until:
                overlay = display.copy()
                cv2.rectangle(overlay, (0, 0), (display.shape[1], display.shape[0]), (0, 180, 0), -1)
                cv2.addWeighted(overlay, 0.15, display, 0.85, 0, display)
                cv2.putText(display, "GATE OPEN", (display.shape[1]//2 - 90, display.shape[0]//2),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 0), 3)

            update_stream_frame(display)

            if args.preview and not _imshow("Defensys", display):
                break

            frame_idx += 1

    except KeyboardInterrupt:
        print("\n[Watch] Stopped")
    finally:
        cap.release()
        video_server.shutdown()
        _destroy_all()


# ---------------------------------------------------------------------------
# Enroll / Recognize Commands
# ---------------------------------------------------------------------------

def expand_image_inputs(inputs: Sequence[Path]) -> List[Path]:
    files: List[Path] = []
    for item in inputs:
        if item.is_dir():
            for ext in ("*.jpg", "*.jpeg", "*.png"):
                files.extend(sorted(item.glob(ext)))
        elif item.is_file():
            files.append(item)
    return files


def cmd_enroll(args: argparse.Namespace) -> None:
    targets = expand_image_inputs(args.images)
    if args.capture:
        targets.extend(capture_samples(
            args.name, args.camera_id, args.samples,
            args.cooldown, args.capture_dir / args.name, args.preview,
        ))
    if not targets:
        print("No images provided — use --images or --capture.")
        return
    images    = load_images(targets)
    encodings = compute_face_encodings(images)
    if not encodings:
        print("No faces extracted. Use clear, frontal, well-lit images.")
        return
    db = FaceDatabase(args.db)
    db.add_person(args.name, encodings)
    print(f"[Enroll] Stored {len(encodings)} encodings for '{args.name}'")
    print("[Enroll] NOTE: embeddings use CLAHE enhancement — re-enroll if upgrading from v1")


def cmd_recognize(args: argparse.Namespace) -> None:
    db = FaceDatabase(args.db)
    names, encodings = db.get_known()
    if not names:
        print("Database empty — run enroll first.")
        return
    resize = args.resize if args.resize and args.resize > 0 else 1.0
    recognize_live(
        args.camera_id, names, encodings,
        args.threshold, resize, max(1, args.stride), args.preview,
        confirm_frames=args.confirm,
        liveness_check=args.liveness,
        liveness_threshold=args.liveness_threshold,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Defensys face-recognition gate")
    p.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    sub = p.add_subparsers(dest="command", required=True)

    # ── watch ──────────────────────────────────────────────────────────────
    w = sub.add_parser("watch", help="Watch camera using webserver profiles (production mode)")
    w.add_argument("--camera-id",          type=int,   default=0)
    w.add_argument("--threshold",          type=float, default=0.35,
                   help="Max cosine distance to accept as a match. Lower = stricter. Default 0.35")
    w.add_argument("--resize",             type=float, default=0.5)
    w.add_argument("--stride",             type=int,   default=3)
    w.add_argument("--preview",            action="store_true")
    w.add_argument("--refresh",            type=int,   default=5,
                   help="Reload webserver profiles every N seconds")
    w.add_argument("--confirm",            type=int,   default=3,
                   help="Consecutive matching frames required before gate opens. Default 3")
    w.add_argument("--liveness",           action="store_true", default=True,
                   help="Enable liveness/anti-spoof check (default on)")
    w.add_argument("--no-liveness",        dest="liveness", action="store_false")
    w.add_argument("--liveness-threshold", type=float, default=40.0,
                   help="Liveness score floor. Lower = more permissive. Default 40")
    w.add_argument("--blinks",             type=int, default=1,
                   help="Blinks required before gate opens (0=disabled, default 1). "
                        "Blocks photo/phone-screen spoofing.")

    # ── enroll ─────────────────────────────────────────────────────────────
    e = sub.add_parser("enroll", help="Add or update a person in face_db.json")
    e.add_argument("--name",         required=True)
    e.add_argument("--images",       type=Path, nargs="*", default=[])
    e.add_argument("--capture",      action="store_true")
    e.add_argument("--camera-id",    type=int,   default=0)
    e.add_argument("--samples",      type=int,   default=5)
    e.add_argument("--cooldown",     type=float, default=1.2)
    e.add_argument("--capture-dir",  type=Path,  default=DEFAULT_CAPTURE_DIR)
    e.add_argument("--preview",      action="store_true")

    # ── recognize ──────────────────────────────────────────────────────────
    r = sub.add_parser("recognize", help="Live recognition loop against face_db.json")
    r.add_argument("--camera-id",          type=int,   default=0)
    r.add_argument("--threshold",          type=float, default=0.35)
    r.add_argument("--resize",             type=float, default=0.5)
    r.add_argument("--stride",             type=int,   default=2)
    r.add_argument("--preview",            action="store_true")
    r.add_argument("--confirm",            type=int,   default=3)
    r.add_argument("--liveness",           action="store_true", default=True)
    r.add_argument("--no-liveness",        dest="liveness", action="store_false")
    r.add_argument("--liveness-threshold", type=float, default=40.0)

    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv or sys.argv[1:])
    if args.command == "watch":
        cmd_watch(args)
    elif args.command == "enroll":
        cmd_enroll(args)
    elif args.command == "recognize":
        cmd_recognize(args)
    else:
        raise ValueError(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
