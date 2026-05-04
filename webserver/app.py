#!/usr/bin/env python3
"""Step 2: Lightweight Flask webserver for managing gate profiles."""
from __future__ import annotations

import atexit
import base64
import json
import os
import socket
import sqlite3
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Iterable, Optional, Tuple

from pyngrok import ngrok, conf

import cv2
import numpy as np

from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
DETECTION_DIR = UPLOAD_DIR / "detections"
DB_PATH = BASE_DIR / "database.db"
CONFIG_PATH = BASE_DIR / "config.json"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DETECTION_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {"surveillance_mode": False}
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {"surveillance_mode": False}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))

ADMIN_USER = "admin"
ADMIN_PASS = "admin123"
CAMERA_ID = int(os.getenv("CAMERA_ID", "0"))
BT_DEVICE_ADDR = os.getenv("BT_DEVICE_ADDR")
BT_CHANNEL = int(os.getenv("BT_CHANNEL", "1"))
BT_TIMEOUT = float(os.getenv("BT_TIMEOUT", "4.0"))

# Face recognition video stream URL
FACE_STREAM_URL = os.getenv("FACE_STREAM_URL", "http://127.0.0.1:5051/video")

# Ngrok configuration
NGROK_AUTH_TOKEN = os.getenv("NGROK_AUTH_TOKEN", "")
NGROK_DOMAIN     = os.getenv("NGROK_DOMAIN", "ileen-comprizable-haphazardly.ngrok-free.dev")
NGROK_ENABLED    = os.getenv("NGROK_ENABLED", "1").lower() in ("1", "true", "yes")


def metadata_path(filename: str) -> Path:
    return (UPLOAD_DIR / filename).with_suffix(".json")


def write_metadata(saved: SavedImage, profile_name: str, profile_id: Optional[int]) -> None:
    payload = {
        "profile_id": profile_id,
        "profile_name": profile_name,
        "stored_filename": saved.filename,
        "original_filename": saved.original_filename,
        "source": saved.source,
        "uploaded_at": saved.created_at,
        "uploaded_iso": datetime.fromtimestamp(saved.created_at).isoformat(),
    }
    metadata_path(saved.filename).write_text(json.dumps(payload, indent=2))


def remove_file_bundle(filename: str) -> None:
    if not filename:
        return
    file_path = UPLOAD_DIR / filename
    file_path.unlink(missing_ok=True)
    metadata_path(filename).unlink(missing_ok=True)


@dataclass
class Profile:
    id: int
    name: str
    image_path: str
    updated_at: float


@dataclass
class SavedImage:
    filename: str
    source: str
    original_filename: Optional[str]
    created_at: float


@dataclass
class GateLog:
    id: int
    actor: str
    action: str
    created_at: float


@dataclass
class Detection:
    id: int
    name: str
    image_path: str
    confidence: float
    detected_at: float


import urllib.request
import urllib.error

# Gate service configuration
GATE_SERVICE_URL = os.getenv("GATE_SERVICE_URL", "http://127.0.0.1:5050")


class GateController:
    """Gate controller that communicates via the shared gate service."""

    def __init__(self, target_addr: Optional[str], channel: int, timeout: float) -> None:
        self.target_addr = target_addr
        self.channel = channel
        self.timeout = timeout
        self.service_url = GATE_SERVICE_URL

    def is_configured(self) -> bool:
        # Check if gate service is reachable
        try:
            req = urllib.request.Request(f"{self.service_url}/health", method="GET")
            with urllib.request.urlopen(req, timeout=2) as resp:
                return resp.status == 200
        except:
            return False

    def unlock(self, actor: str) -> bool:
        """Send unlock request to the gate service."""
        try:
            data = json.dumps({"actor": actor, "reason": "webserver"}).encode()
            req = urllib.request.Request(
                f"{self.service_url}/unlock",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode())
                success = result.get("success", False)
                response = result.get("response", "")
                if success:
                    print(f"[GateController] Unlock sent by {actor} -> {response}")
                else:
                    print(f"[GateController] Unlock failed for {actor}: {response}")
                return success
        except urllib.error.URLError as e:
            print(f"[GateController] Gate service error: {e}")
            return False
        except Exception as e:
            print(f"[GateController] Error: {e}")
            return False


class ProfileStore:
    """Tiny helper over sqlite for CRUD operations."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    image_path TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gate_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS detections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    image_path TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0,
                    detected_at REAL NOT NULL
                )
                """
            )

    def list_profiles(self) -> Iterable[Profile]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, image_path, updated_at FROM profiles ORDER BY updated_at DESC"
            ).fetchall()
        return [Profile(**dict(row)) for row in rows]

    def get_profile(self, profile_id: int) -> Optional[Profile]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, image_path, updated_at FROM profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
        return Profile(**dict(row)) if row else None

    def add_profile(self, name: str, image_path: str) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO profiles (name, image_path, updated_at) VALUES (?, ?, ?)",
                (name, image_path, time.time()),
            )
            return int(cursor.lastrowid)

    def update_profile(self, profile_id: int, name: str, image_path: Optional[str]) -> None:
        with self._connect() as conn:
            if image_path:
                conn.execute(
                    "UPDATE profiles SET name = ?, image_path = ?, updated_at = ? WHERE id = ?",
                    (name, image_path, time.time(), profile_id),
                )
            else:
                conn.execute(
                    "UPDATE profiles SET name = ?, updated_at = ? WHERE id = ?",
                    (name, time.time(), profile_id),
                )

    def delete_profile(self, profile_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))

    def add_gate_log(self, actor: str, action: str) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO gate_logs (actor, action, created_at) VALUES (?, ?, ?)",
                (actor, action, time.time()),
            )
            return int(cursor.lastrowid)

    def list_gate_logs(self, limit: int = 25) -> Iterable[GateLog]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, actor, action, created_at FROM gate_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [GateLog(**dict(row)) for row in rows]

    def add_detection(self, name: str, image_path: str, confidence: float) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO detections (name, image_path, confidence, detected_at) VALUES (?, ?, ?, ?)",
                (name, image_path, confidence, time.time()),
            )
            return int(cursor.lastrowid)

    def list_detections(self, limit: int = 30) -> Iterable[Detection]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, image_path, confidence, detected_at FROM detections ORDER BY detected_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [Detection(**dict(row)) for row in rows]

    def clear_detections(self) -> int:
        with self._connect() as conn:
            cursor = conn.execute("SELECT image_path FROM detections")
            paths = [r[0] for r in cursor.fetchall()]
            conn.execute("DELETE FROM detections")
        # Delete files too
        for rel in paths:
            try:
                (UPLOAD_DIR / rel).unlink(missing_ok=True)
            except Exception:
                pass
        return len(paths)


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.getenv("WEB_SECRET", "dev-secret")
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 8 MB uploads
    app.config["UPLOAD_FOLDER"] = str(UPLOAD_DIR)
    store = ProfileStore(DB_PATH)
    gate_controller = GateController(BT_DEVICE_ADDR, BT_CHANNEL, BT_TIMEOUT)

    @app.template_filter("datetimeformat")
    def datetimeformat(value: float) -> str:
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")

    def login_required(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if session.get("user") != ADMIN_USER:
                return redirect(url_for("login"))
            return func(*args, **kwargs)

        return wrapper

    def save_image(file_obj: FileStorage | None, data_url: str | None) -> Optional[SavedImage]:
        timestamp = time.time()
        if file_obj and file_obj.filename:
            filename = secure_filename(file_obj.filename)
            ext = Path(filename).suffix or ".jpg"
            stem = f"upload_{int(timestamp)}_{uuid.uuid4().hex}{ext}"
            dest = UPLOAD_DIR / stem
            file_obj.save(dest)
            return SavedImage(dest.name, "upload", file_obj.filename, timestamp)
        if data_url:
            try:
                header, encoded = data_url.split(",", 1)
            except ValueError:
                return None
            if not header.startswith("data:image"):
                return None
            data = base64.b64decode(encoded)
            stem = f"capture_{int(timestamp)}_{uuid.uuid4().hex}.jpg"
            dest = UPLOAD_DIR / stem
            dest.write_bytes(data)
            return SavedImage(dest.name, "capture", None, timestamp)
        return None

    @app.get("/")
    def index() -> Response:
        if session.get("user") == ADMIN_USER:
            return redirect(url_for("dashboard"))
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Response:
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if username == ADMIN_USER and password == ADMIN_PASS:
                session["user"] = ADMIN_USER
                flash("Welcome back.", "success")
                return redirect(url_for("dashboard"))
            flash("Invalid credentials.", "error")
        return render_template("login.html")

    @app.get("/logout")
    def logout() -> Response:
        session.clear()
        flash("Logged out.", "info")
        return redirect(url_for("login"))

    @app.get("/profiles")
    @login_required
    def dashboard() -> Response:
        profiles = list(store.list_profiles())
        logs = list(store.list_gate_logs())
        detections = list(store.list_detections(limit=30))
        cfg = load_config()
        return render_template(
            "dashboard.html",
            profiles=profiles,
            gate_logs=logs,
            detections=detections,
            surveillance_on=bool(cfg.get("surveillance_mode")),
        )

    @app.post("/profiles")
    @login_required
    def create_profile() -> Response:
        name = request.form.get("name", "").strip()
        upload = request.files.get("photo")
        captured = request.form.get("captured_image")
        if not name:
            flash("Name is required.", "error")
            return redirect(url_for("dashboard"))
        saved_image = save_image(upload, captured)
        if not saved_image:
            flash("Provide an uploaded or captured image.", "error")
            return redirect(url_for("dashboard"))
        profile_id = store.add_profile(name, saved_image.filename)
        write_metadata(saved_image, name, profile_id)
        flash(f"Profile for {name} added.", "success")
        return redirect(url_for("dashboard"))

    @app.get("/profiles/<int:profile_id>/edit")
    @login_required
    def edit_profile(profile_id: int) -> Response:
        profile = store.get_profile(profile_id)
        if not profile:
            flash("Profile not found.", "error")
            return redirect(url_for("dashboard"))
        return render_template("edit_profile.html", profile=profile)

    @app.post("/profiles/<int:profile_id>")
    @login_required
    def update_profile(profile_id: int) -> Response:
        profile = store.get_profile(profile_id)
        if not profile:
            flash("Profile not found.", "error")
            return redirect(url_for("dashboard"))
        name = request.form.get("name", "").strip()
        upload = request.files.get("photo")
        captured = request.form.get("captured_image")
        if not name:
            flash("Name is required.", "error")
            return redirect(url_for("edit_profile", profile_id=profile_id))
        saved_image = save_image(upload, captured)
        if saved_image and profile.image_path:
            remove_file_bundle(profile.image_path)
        store.update_profile(profile_id, name, saved_image.filename if saved_image else None)
        if saved_image:
            write_metadata(saved_image, name, profile_id)
        flash("Profile updated.", "success")
        return redirect(url_for("dashboard"))

    @app.post("/profiles/<int:profile_id>/delete")
    @login_required
    def delete_profile(profile_id: int) -> Response:
        profile = store.get_profile(profile_id)
        if profile and profile.image_path:
            remove_file_bundle(profile.image_path)
        store.delete_profile(profile_id)
        flash("Profile deleted.", "info")
        return redirect(url_for("dashboard"))

    @app.get("/uploads/<path:filename>")
    @login_required
    def uploaded_file(filename: str) -> Response:
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    @app.get("/sw.js")
    def service_worker() -> Response:
        # Served from root so its scope covers the whole site, not just /static/.
        resp = send_from_directory(app.static_folder, "js/sw.js", mimetype="application/javascript")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.post("/api/gate/log")
    def api_gate_log() -> Response:
        """API endpoint for face recognition to log gate events (no auth required)."""
        try:
            data = request.get_json() or {}
            actor = data.get("actor", "unknown")
            action = data.get("action", "face_recognition_unlock")
            log_id = store.add_gate_log(actor, action)
            return Response(
                json.dumps({"status": "ok", "log_id": log_id}),
                status=200,
                mimetype="application/json"
            )
        except Exception as e:
            return Response(
                json.dumps({"status": "error", "message": str(e)}),
                status=500,
                mimetype="application/json"
            )

    @app.get("/api/config")
    def api_config() -> Response:
        """Public config endpoint — face_gate.py polls this."""
        return Response(json.dumps(load_config()), mimetype="application/json")

    @app.post("/api/config/surveillance")
    @login_required
    def api_toggle_surveillance() -> Response:
        cfg = load_config()
        body = request.get_json(silent=True) or {}
        if "enabled" in body:
            cfg["surveillance_mode"] = bool(body["enabled"])
        else:
            cfg["surveillance_mode"] = not cfg.get("surveillance_mode", False)
        save_config(cfg)
        return Response(json.dumps(cfg), mimetype="application/json")

    @app.post("/api/detection/log")
    def api_detection_log() -> Response:
        """Receive a detection from face_gate.py — base64 image + metadata."""
        cfg = load_config()
        if not cfg.get("surveillance_mode"):
            return Response(json.dumps({"status": "off"}), mimetype="application/json")
        try:
            data = request.get_json() or {}
            name = data.get("name", "Unknown")
            confidence = float(data.get("confidence", 0.0))
            image_b64 = data.get("image_b64", "")
            if not image_b64:
                return Response(json.dumps({"status": "error", "message": "no image"}),
                                status=400, mimetype="application/json")
            img_bytes = base64.b64decode(image_b64)
            stamp = int(time.time() * 1000)
            safe_name = secure_filename(name) or "Unknown"
            filename = f"{stamp}_{safe_name}.jpg"
            (DETECTION_DIR / filename).write_bytes(img_bytes)
            rel_path = f"detections/{filename}"
            det_id = store.add_detection(name, rel_path, confidence)
            return Response(json.dumps({"status": "ok", "id": det_id}), mimetype="application/json")
        except Exception as e:
            return Response(json.dumps({"status": "error", "message": str(e)}),
                            status=500, mimetype="application/json")

    @app.get("/api/detections")
    @login_required
    def api_detections() -> Response:
        dets = list(store.list_detections(limit=60))
        out = [
            {
                "id": d.id,
                "name": d.name,
                "image_path": d.image_path,
                "confidence": d.confidence,
                "detected_at": d.detected_at,
                "formatted_time": datetime.fromtimestamp(d.detected_at).strftime("%Y-%m-%d %H:%M:%S"),
                "is_known": d.name != "Unknown",
            }
            for d in dets
        ]
        return Response(json.dumps(out), mimetype="application/json")

    @app.post("/api/detections/clear")
    @login_required
    def api_clear_detections() -> Response:
        n = store.clear_detections()
        return Response(json.dumps({"status": "ok", "deleted": n}), mimetype="application/json")

    @app.get("/api/gate/logs")
    @login_required
    def api_gate_logs() -> Response:
        """Get recent gate logs as JSON for live updates."""
        logs = list(store.list_gate_logs(limit=50))
        log_data = [
            {
                "id": log.id,
                "actor": log.actor,
                "action": log.action,
                "created_at": log.created_at,
                "formatted_time": datetime.fromtimestamp(log.created_at).strftime("%Y-%m-%d %H:%M"),
                "is_face": "face_recognition" in log.action,
            }
            for log in logs
        ]
        return Response(json.dumps(log_data), mimetype="application/json")

    @app.post("/gate/unlock")
    @login_required
    def unlock_gate() -> Response:
        if not gate_controller.is_configured():
            payload = {
                "status": "error",
                "message": "Bluetooth target not configured. Set BT_DEVICE_ADDR.",
            }
            return Response(json.dumps(payload), status=400, mimetype="application/json")
        actor = session.get("user", "unknown")
        success = gate_controller.unlock(actor)
        if success:
            store.add_gate_log(actor, "manual_web_unlock")
        payload = {
            "status": "ok" if success else "error",
            "message": "Gate unlock signal sent." if success else "Unable to unlock gate.",
        }
        status_code = 200 if success else 500
        return Response(json.dumps(payload), status=status_code, mimetype="application/json")

    def proxy_face_stream():
        """Proxy the video stream from face recognition service."""
        import urllib.request
        import urllib.error
        
        try:
            # Try to connect to face recognition video stream
            req = urllib.request.Request(FACE_STREAM_URL)
            response = urllib.request.urlopen(req, timeout=5)
            
            # Stream the data through — large chunks to reduce read() overhead
            while True:
                chunk = response.read(32768)
                if not chunk:
                    break
                yield chunk
        except (urllib.error.URLError, TimeoutError, ConnectionRefusedError) as e:
            # Face recognition not running, show placeholder
            placeholder = np.zeros((360, 480, 3), dtype=np.uint8)
            cv2.putText(
                placeholder,
                "Face Recognition",
                (100, 150),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (100, 100, 100),
                2,
                cv2.LINE_AA,
            )
            cv2.putText(
                placeholder,
                "Not Running",
                (130, 200),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.8,
                (0, 0, 200),
                2,
                cv2.LINE_AA,
            )
            cv2.putText(
                placeholder,
                "Start face_gate.py watch",
                (70, 280),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (150, 150, 150),
                1,
                cv2.LINE_AA,
            )
            ret, buffer = cv2.imencode(".jpg", placeholder)
            while True:
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + buffer.tobytes() + b"\r\n"
                time.sleep(2)

    @app.get("/video/feed")
    @login_required
    def video_feed() -> Response:
        return Response(proxy_face_stream(), mimetype="multipart/x-mixed-replace; boundary=frame")

    return app


app = create_app()


def start_ngrok(port: int) -> str:
    conf.get_default().auth_token = NGROK_AUTH_TOKEN
    opts = {"proto": "http"}
    if NGROK_DOMAIN:
        opts["domain"] = NGROK_DOMAIN
    tunnel = ngrok.connect(port, **opts)
    public_url = tunnel.public_url
    print("\n" + "=" * 60)
    print("  DEFENSYS GATE CONTROL SYSTEM")
    print("=" * 60)
    print(f"  Local URL:  http://127.0.0.1:{port}")
    print(f"  Public URL: {public_url}")
    print("=" * 60 + "\n")
    return public_url


def cleanup_ngrok():
    ngrok.kill()


if __name__ == "__main__":
    port = 8000
    if NGROK_ENABLED:
        atexit.register(cleanup_ngrok)
        start_ngrok(port)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
