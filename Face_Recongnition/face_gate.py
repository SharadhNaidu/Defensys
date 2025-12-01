#!/usr/bin/env python3
"""Minimal live face-recognition loop for a Raspberry Pi 4B gate controller."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import socket
import subprocess
import urllib.request
import urllib.error
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

import cv2
import numpy as np
import onnxruntime as ort

# Gate service URL
GATE_SERVICE_URL = os.getenv("GATE_SERVICE_URL", "http://127.0.0.1:5050")

# Default locations inside the Face_Recongnition workspace.
ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = ROOT_DIR / "data" / "face_db.json"
DEFAULT_CAPTURE_DIR = ROOT_DIR / "data" / "known_faces"
MODEL_DIR = ROOT_DIR / "models"

DETECTOR_PROTO = MODEL_DIR / "deploy.prototxt"
DETECTOR_MODEL = MODEL_DIR / "res10_300x300_ssd_iter_140000_fp16.caffemodel"
EMBED_MODEL = MODEL_DIR / "face_recognition_sface.onnx"

MODEL_SOURCES = {
    DETECTOR_PROTO: "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/dnn/face_detector/deploy.prototxt",
    DETECTOR_MODEL: "https://github.com/opencv/opencv_3rdparty/raw/dnn_samples_face_detector_20180205_fp16/res10_300x300_ssd_iter_140000_fp16.caffemodel",
    EMBED_MODEL: "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}


def download_if_missing(dest: Path, url: str) -> None:
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url} -> {dest}")
    urllib.request.urlretrieve(url, dest)


def ensure_models() -> None:
    for path, url in MODEL_SOURCES.items():
        download_if_missing(path, url)


class FaceDatabase:
    """Serializes face embeddings alongside a label for quick reuse."""

    def __init__(self, db_path: Path) -> None:
        self.path = db_path
        self.people: List[Dict[str, object]] = []
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            self.people = json.loads(self.path.read_text())
        else:
            self.people = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.people, indent=2))

    def add_person(self, name: str, encodings: Sequence[Sequence[float]]) -> None:
        encodings = [list(map(float, enc)) for enc in encodings]
        filtered = [p for p in self.people if p["name"].lower() != name.lower()]
        filtered.append(
            {
                "name": name,
                "encodings": encodings,
                "updated_at": time.time(),
            }
        )
        self.people = filtered
        self.save()

    def get_known(self) -> Tuple[List[str], np.ndarray]:
        names: List[str] = []
        vectors: List[np.ndarray] = []
        for person in self.people:
            person_name = str(person["name"])
            for encoding in person.get("encodings", []):
                names.append(person_name)
                vectors.append(np.array(encoding, dtype=np.float32))
        if not names:
            return [], np.empty((0, 0), dtype=np.float32)
        stacked = np.vstack(vectors).astype(np.float32)
        return names, stacked


@dataclass
class Detection:
    left: int
    top: int
    right: int
    bottom: int
    confidence: float


class FaceDetector:
    def __init__(self, proto: Path, weights: Path, conf_threshold: float = 0.65) -> None:
        self.net = cv2.dnn.readNetFromCaffe(str(proto), str(weights))
        self.conf_threshold = conf_threshold

    def detect(self, frame: np.ndarray, min_size: int = 40) -> List[Detection]:
        (h, w) = frame.shape[:2]
        blob = cv2.dnn.blobFromImage(frame, 1.0, (300, 300), (104.0, 177.0, 123.0), swapRB=False)
        self.net.setInput(blob)
        detections = self.net.forward()
        faces: List[Detection] = []
        for i in range(detections.shape[2]):
            confidence = float(detections[0, 0, i, 2])
            if confidence < self.conf_threshold:
                continue
            box = detections[0, 0, i, 3:7] * np.array([w, h, w, h])
            left, top, right, bottom = box.astype(int)
            left, top = max(0, left), max(0, top)
            right, bottom = min(w, right), min(h, bottom)
            if right - left < min_size or bottom - top < min_size:
                continue
            faces.append(Detection(left, top, right, bottom, confidence))
        faces.sort(key=lambda det: (det.right - det.left) * (det.bottom - det.top), reverse=True)
        return faces


class FaceEmbedder:
    def __init__(self, model_path: Path) -> None:
        providers = ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(model_path), providers=providers)
        self.input_name = self.session.get_inputs()[0].name

    def embed(self, face_bgr: np.ndarray) -> Optional[np.ndarray]:
        if face_bgr.size == 0:
            return None
        face = cv2.resize(face_bgr, (112, 112), interpolation=cv2.INTER_AREA)
        face = cv2.cvtColor(face, cv2.COLOR_BGR2RGB).astype(np.float32)
        face = face / 127.5 - 1.0
        face = np.transpose(face, (2, 0, 1))[np.newaxis, :, :, :]
        embedding = self.session.run(None, {self.input_name: face})[0].reshape(-1).astype(np.float32)
        norm = np.linalg.norm(embedding)
        if not norm:
            return None
        return embedding / norm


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
        raise RuntimeError(f"Unable to open camera {camera_id}")
    detector = get_detector()
    output_dir.mkdir(parents=True, exist_ok=True)
    saved_frames: List[Path] = []
    last_capture = 0.0
    print("Press 'q' to abort capturing.")
    try:
        while len(saved_frames) < sample_count:
            ok, frame = cap.read()
            if not ok:
                continue
            preview = frame.copy()
            faces = detector.detect(frame)
            if faces:
                f0 = faces[0]
                cv2.rectangle(preview, (f0.left, f0.top), (f0.right, f0.bottom), (0, 200, 0), 2)
            cv2.putText(
                preview,
                f"Capturing {len(saved_frames)+1}/{sample_count}",
                (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (0, 200, 0),
                2,
            )
            if display:
                cv2.imshow("capture", preview)
            now = time.time()
            if now - last_capture >= cooldown and faces:
                filename = f"{name}_{int(now)}_{len(saved_frames)}.jpg"
                path = output_dir / filename
                cv2.imwrite(str(path), frame)
                saved_frames.append(path)
                last_capture = now
                print(f"Saved sample -> {path}")
            key = cv2.waitKey(1) & 0xFF if display else 0xFF
            if key == ord("q"):
                break
    finally:
        cap.release()
        if display:
            cv2.destroyWindow("capture")
    return saved_frames


def load_images(paths: Iterable[Path]) -> List[np.ndarray]:
    images: List[np.ndarray] = []
    for path in paths:
        image = cv2.imread(str(path))
        if image is None:
            print(f"WARNING: Unable to read {path}")
            continue
        images.append(image)
    return images


def compute_face_encodings(images: Sequence[np.ndarray]) -> List[np.ndarray]:
    detector = get_detector()
    embedder = get_embedder()
    encodings: List[np.ndarray] = []
    for image in images:
        faces = detector.detect(image)
        for face in faces:
            embedding = embedder.embed(image[face.top : face.bottom, face.left : face.right])
            if embedding is not None:
                encodings.append(embedding)
    return encodings


def recognize_live(
    camera_id: int,
    names: Sequence[str],
    encodings: np.ndarray,
    threshold: float,
    resize_ratio: float,
    detection_stride: int,
    preview: bool,
) -> None:
    cap = cv2.VideoCapture(camera_id)
    if not cap.isOpened():
        raise RuntimeError(f"Unable to open camera {camera_id}")
    detector = get_detector()
    embedder = get_embedder()
    notifier = GateNotifier()
    frame_idx = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue
            processed = frame
            if resize_ratio != 1.0:
                processed = cv2.resize(
                    frame,
                    (0, 0),
                    fx=resize_ratio,
                    fy=resize_ratio,
                    interpolation=cv2.INTER_AREA,
                )
            display_frame = frame.copy()
            matches: List[Tuple[str, Detection]] = []
            if frame_idx % detection_stride == 0:
                faces = detector.detect(processed)
                for det in faces:
                    face_roi = processed[det.top : det.bottom, det.left : det.right]
                    embedding = embedder.embed(face_roi)
                    name = "Unknown"
                    if embedding is not None and len(encodings):
                        scores = np.dot(encodings, embedding)
                        best_idx = int(np.argmax(scores))
                        distance = 1.0 - float(scores[best_idx])
                        if distance <= threshold:
                            name = names[best_idx]
                            notifier.notify_match(name)
                    matches.append((name, det))

            for name, det in matches:
                scale = 1.0 / resize_ratio if resize_ratio else 1.0
                left = int(det.left * scale)
                top = int(det.top * scale)
                right = int(det.right * scale)
                bottom = int(det.bottom * scale)
                cv2.rectangle(display_frame, (left, top), (right, bottom), (0, 255, 0), 2)
                cv2.putText(
                    display_frame,
                    f"{name}",
                    (left, max(20, top - 10)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (0, 255, 0),
                    2,
                )
            if preview:
                cv2.imshow("face-gate", display_frame)
                key = cv2.waitKey(1) & 0xFF
                if key == ord("q"):
                    break
            frame_idx += 1
    finally:
        cap.release()
        if preview:
            cv2.destroyWindow("face-gate")


class GateNotifier:
    """Sends unlock requests to the gate service with a cooldown."""

    def __init__(self) -> None:
        self.service_url = GATE_SERVICE_URL
        self.webserver_url = os.getenv("WEBSERVER_URL", "http://127.0.0.1:8000")
        self.cooldown = float(os.getenv("BT_COOLDOWN", "5.0"))
        self._last_sent = 0.0

    def _send_unlock(self, actor: str, reason: str = "face_recognition") -> Tuple[bool, str]:
        """Send unlock request to gate service."""
        try:
            data = json.dumps({"actor": actor, "reason": reason}).encode()
            req = urllib.request.Request(
                f"{self.service_url}/unlock",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode())
                return result.get("success", False), result.get("response", "")
        except urllib.error.URLError as e:
            return False, f"Gate service error: {e}"
        except Exception as e:
            return False, str(e)

    def _log_to_webserver(self, actor: str, action: str = "face_recognition_unlock") -> None:
        """Log gate event to webserver database."""
        try:
            data = json.dumps({"actor": actor, "action": action}).encode()
            req = urllib.request.Request(
                f"{self.webserver_url}/api/gate/log",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                pass  # Just fire and forget
        except Exception as e:
            print(f"[GateNotifier] Failed to log to webserver: {e}")

    def notify_match(self, name: str) -> None:
        now = time.time()
        if now - self._last_sent < self.cooldown:
            return
        success, message = self._send_unlock(name)
        if success:
            print(f"[GateNotifier] ✓ Gate opened for {name}: {message or 'ACK'}")
            self._log_to_webserver(name)  # Log to webserver
            self._last_sent = now
        else:
            print(f"[GateNotifier] ✗ Failed to open for {name}: {message}")


# Global frame buffer for video streaming
_current_frame: Optional[bytes] = None
_frame_lock = threading.Lock()
_stream_port = int(os.getenv("STREAM_PORT", "5051"))


class VideoStreamHandler(BaseHTTPRequestHandler):
    """HTTP handler for MJPEG video streaming."""
    
    def log_message(self, format, *args):
        pass  # Suppress HTTP logs
    
    def do_GET(self):
        if self.path == "/video":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            
            try:
                while True:
                    with _frame_lock:
                        frame_data = _current_frame
                    
                    if frame_data:
                        self.wfile.write(b"--frame\r\n")
                        self.wfile.write(b"Content-Type: image/jpeg\r\n\r\n")
                        self.wfile.write(frame_data)
                        self.wfile.write(b"\r\n")
                    
                    time.sleep(0.033)  # ~30 FPS
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok"}).encode())
        else:
            self.send_response(404)
            self.end_headers()


def start_video_server(port: int) -> HTTPServer:
    """Start the video streaming HTTP server in a background thread."""
    server = HTTPServer(("0.0.0.0", port), VideoStreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"[VideoStream] Streaming on http://0.0.0.0:{port}/video")
    return server


def update_stream_frame(frame: np.ndarray) -> None:
    """Update the global frame buffer for streaming."""
    global _current_frame
    ret, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if ret:
        with _frame_lock:
            _current_frame = buffer.tobytes()


WEBSERVER_UPLOADS = ROOT_DIR.parent / "webserver" / "uploads"


def load_webserver_profiles() -> Tuple[List[str], np.ndarray]:
    """Load profiles from webserver uploads folder and compute embeddings."""
    if not WEBSERVER_UPLOADS.exists():
        return [], np.empty((0, 0), dtype=np.float32)
    
    detector = get_detector()
    embedder = get_embedder()
    
    names: List[str] = []
    embeddings: List[np.ndarray] = []
    
    for json_file in WEBSERVER_UPLOADS.glob("*.json"):
        try:
            data = json.loads(json_file.read_text())
            profile_name = data.get("profile_name")
            stored_filename = data.get("stored_filename")
            
            if not profile_name or not stored_filename:
                continue
            
            image_path = WEBSERVER_UPLOADS / stored_filename
            if not image_path.exists():
                continue
            
            image = cv2.imread(str(image_path))
            if image is None:
                print(f"[Profiles] Cannot read: {image_path.name}")
                continue
            
            faces = detector.detect(image)
            if not faces:
                print(f"[Profiles] No face in: {profile_name}")
                continue
            
            face = faces[0]
            face_roi = image[face.top:face.bottom, face.left:face.right]
            embedding = embedder.embed(face_roi)
            
            if embedding is not None:
                names.append(profile_name)
                embeddings.append(embedding)
                print(f"[Profiles] Loaded: {profile_name}")
        except Exception as e:
            print(f"[Profiles] Error loading {json_file.name}: {e}")
    
    if not embeddings:
        return [], np.empty((0, 0), dtype=np.float32)
    
    return names, np.vstack(embeddings).astype(np.float32)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Face-recognition helper for the gate project")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to JSON face database")
    sub = parser.add_subparsers(dest="command", required=True)

    # Watch command - uses webserver profiles
    watch = sub.add_parser("watch", help="Watch camera and unlock gate for faces registered via webserver")
    watch.add_argument("--camera-id", type=int, default=0, help="USB camera index")
    watch.add_argument("--threshold", type=float, default=0.45, help="Max cosine distance (lower is stricter)")
    watch.add_argument("--resize", type=float, default=0.5, help="Scale factor for processing")
    watch.add_argument("--stride", type=int, default=3, help="Run detector every N frames")
    watch.add_argument("--preview", action="store_true", help="Show OpenCV window")
    watch.add_argument("--refresh", type=int, default=5, help="Refresh profiles every N seconds")

    enroll = sub.add_parser("enroll", help="Add or update a person in the database")
    enroll.add_argument("--name", required=True, help="Person label")
    enroll.add_argument(
        "--images",
        type=Path,
        nargs="*",
        default=[],
        help="One or more image files or directories containing images",
    )
    enroll.add_argument(
        "--capture",
        action="store_true",
        help="Capture additional samples from the USB camera while enrolling",
    )
    enroll.add_argument("--camera-id", type=int, default=0, help="Camera index for capture")
    enroll.add_argument("--samples", type=int, default=5, help="Number of live samples to capture")
    enroll.add_argument("--cooldown", type=float, default=1.2, help="Seconds to wait between captures")
    enroll.add_argument(
        "--capture-dir",
        type=Path,
        default=DEFAULT_CAPTURE_DIR,
        help="Where to store captured frames",
    )
    enroll.add_argument("--preview", action="store_true", help="Show camera preview while capturing")

    recognize = sub.add_parser("recognize", help="Start the live recognition loop")
    recognize.add_argument("--camera-id", type=int, default=0, help="USB camera index")
    recognize.add_argument("--threshold", type=float, default=0.38, help="Max cosine distance (lower is stricter)")
    recognize.add_argument(
        "--resize", type=float, default=0.5, help="Scale factor (<1 reduces load, >1 upsamples)")
    recognize.add_argument(
        "--stride",
        type=int,
        default=2,
        help="Run the detector every N frames to cut CPU usage",
    )
    recognize.add_argument("--preview", action="store_true", help="Show an OpenCV window with detections")

    return parser.parse_args(argv)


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
    captured: List[Path] = []
    if args.capture:
        capture_dir = args.capture_dir / args.name
        captured = capture_samples(
            args.name,
            args.camera_id,
            args.samples,
            args.cooldown,
            capture_dir,
            args.preview,
        )
    targets.extend(captured)
    if not targets:
        print("No images provided. Use --images or --capture.")
        return
    images = load_images(targets)
    if not images:
        print("No valid images could be loaded.")
        return
    encodings = compute_face_encodings(images)
    if not encodings:
        print("Unable to extract faces. Make sure the images contain a clear frontal face.")
        return
    db = FaceDatabase(args.db)
    db.add_person(args.name, encodings)
    print(f"Stored {len(encodings)} encodings for {args.name} in {args.db}")


def cmd_recognize(args: argparse.Namespace) -> None:
    db = FaceDatabase(args.db)
    names, encodings = db.get_known()
    if not len(names):
        print("Database is empty. Enroll at least one person first.")
        return
    resize = args.resize if args.resize and args.resize > 0 else 1.0
    recognize_live(
        args.camera_id,
        names,
        encodings,
        args.threshold,
        resize,
        max(1, args.stride),
        args.preview,
    )


def cmd_watch(args: argparse.Namespace) -> None:
    """Watch mode - uses webserver profiles and auto-refreshes."""
    print("\n" + "=" * 60)
    print("  DEFENSYS FACE RECOGNITION - WATCH MODE")
    print("=" * 60)
    print(f"  Camera:    {args.camera_id}")
    print(f"  Threshold: {args.threshold}")
    print(f"  Refresh:   every {args.refresh}s")
    print(f"  Preview:   {'ON' if args.preview else 'OFF'}")
    print(f"  Stream:    http://0.0.0.0:{_stream_port}/video")
    print(f"  Bluetooth: {os.getenv('BT_DEVICE_ADDR', 'NOT SET')}")
    print("=" * 60 + "\n")
    
    # Start video streaming server
    video_server = start_video_server(_stream_port)
    
    names, encodings = load_webserver_profiles()
    print(f"[Watch] Loaded {len(names)} profile(s) from webserver\n")
    
    if len(names) == 0:
        print("No profiles found yet. Waiting for profiles via webserver...")
        print(f"Looking in: {WEBSERVER_UPLOADS}")
    
    cap = cv2.VideoCapture(args.camera_id)
    if not cap.isOpened():
        print(f"[ERROR] Cannot open camera {args.camera_id}")
        return
    
    detector = get_detector()
    embedder = get_embedder()
    notifier = GateNotifier()
    
    frame_idx = 0
    last_refresh = time.time()
    resize = args.resize if args.resize and args.resize > 0 else 1.0
    
    # Track detected faces for display persistence
    last_matches: List[Tuple[str, int, int, int, int, Tuple[int,int,int]]] = []
    
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                continue
            
            # Periodically refresh profiles
            now = time.time()
            if now - last_refresh >= args.refresh:
                new_names, new_encodings = load_webserver_profiles()
                if len(new_names) > 0:
                    names, encodings = new_names, new_encodings
                    print(f"[Watch] Refreshed: {len(names)} profile(s)")
                last_refresh = now
            
            processed = frame
            if resize != 1.0:
                processed = cv2.resize(frame, (0, 0), fx=resize, fy=resize, interpolation=cv2.INTER_AREA)
            
            display_frame = frame.copy()
            
            # Add timestamp overlay
            timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
            cv2.putText(display_frame, timestamp, (10, 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            cv2.putText(display_frame, f"Profiles: {len(names)}", (10, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
            
            if frame_idx % args.stride == 0:
                last_matches = []
                faces = detector.detect(processed)
                for det in faces:
                    face_roi = processed[det.top:det.bottom, det.left:det.right]
                    embedding = embedder.embed(face_roi)
                    
                    name = "Unknown"
                    color = (0, 0, 255)  # Red for unknown
                    
                    if embedding is not None and len(encodings) > 0:
                        scores = np.dot(encodings, embedding)
                        best_idx = int(np.argmax(scores))
                        distance = 1.0 - float(scores[best_idx])
                        
                        if distance <= args.threshold:
                            name = names[best_idx]
                            color = (0, 255, 0)  # Green for recognized
                            notifier.notify_match(name)
                    
                    # Scale coordinates back if resized
                    scale = 1.0 / resize
                    left = int(det.left * scale)
                    top = int(det.top * scale)
                    right = int(det.right * scale)
                    bottom = int(det.bottom * scale)
                    
                    last_matches.append((name, left, top, right, bottom, color))
            
            # Draw all detected faces
            for name, left, top, right, bottom, color in last_matches:
                cv2.rectangle(display_frame, (left, top), (right, bottom), color, 2)
                # Draw name background
                (text_w, text_h), _ = cv2.getTextSize(name, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
                cv2.rectangle(display_frame, (left, max(0, top - 30)), (left + text_w + 10, top), color, -1)
                cv2.putText(display_frame, name, (left + 5, max(25, top - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            
            # Update the stream frame
            update_stream_frame(display_frame)
            
            if args.preview:
                cv2.imshow("Defensys Watch", display_frame)
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
            
            frame_idx += 1
    
    except KeyboardInterrupt:
        print("\n[Watch] Stopped by user")
    finally:
        cap.release()
        video_server.shutdown()
        if args.preview:
            cv2.destroyAllWindows()


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv or sys.argv[1:])
    if args.command == "watch":
        cmd_watch(args)
    elif args.command == "enroll":
        cmd_enroll(args)
    elif args.command == "recognize":
        cmd_recognize(args)
    else:
        raise ValueError(f"Unexpected command {args.command}")


if __name__ == "__main__":
    main()
