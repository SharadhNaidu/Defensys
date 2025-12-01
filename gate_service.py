#!/usr/bin/env python3
"""
Shared Gate Service - Central Bluetooth gate controller.

This service handles all Bluetooth communication with the ESP32 gate.
Both the webserver and face recognition send HTTP requests to this service
instead of directly connecting to Bluetooth.

Run this service first, then start webserver and face recognition.
"""
import os
import socket
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
import json

# Configuration
BT_DEVICE_ADDR = os.getenv("BT_DEVICE_ADDR", "68:25:DD:33:CD:D6")
BT_CHANNEL = int(os.getenv("BT_CHANNEL", "1"))
BT_TIMEOUT = float(os.getenv("BT_TIMEOUT", "8.0"))
SERVICE_PORT = int(os.getenv("GATE_SERVICE_PORT", "5050"))

# Global lock to prevent concurrent Bluetooth access
bt_lock = threading.Lock()
last_unlock_time = 0.0
COOLDOWN = 3.0  # seconds between unlock commands


def send_bt_command(command: str) -> tuple[bool, str]:
    """Send a command to ESP32 via Bluetooth RFCOMM."""
    global last_unlock_time
    
    if not BT_DEVICE_ADDR:
        return False, "BT_DEVICE_ADDR not configured"
    
    # Check cooldown
    now = time.time()
    if command == "OPEN" and (now - last_unlock_time) < COOLDOWN:
        remaining = COOLDOWN - (now - last_unlock_time)
        return True, f"Cooldown active ({remaining:.1f}s remaining)"
    
    with bt_lock:
        sock = None
        try:
            sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            sock.settimeout(BT_TIMEOUT)
            
            print(f"[BT] Connecting to {BT_DEVICE_ADDR}...")
            sock.connect((BT_DEVICE_ADDR, BT_CHANNEL))
            
            print(f"[BT] Sending: {command}")
            sock.send(f"{command}\n".encode("utf-8"))
            
            # Wait for response
            try:
                data = sock.recv(64)
                response = data.decode("utf-8", errors="ignore").strip()
                print(f"[BT] Response: {response}")
                
                if command == "OPEN":
                    last_unlock_time = time.time()
                
                return True, response
            except socket.timeout:
                if command == "OPEN":
                    last_unlock_time = time.time()
                return True, "No ACK (timeout)"
                
        except OSError as e:
            print(f"[BT] Error: {e}")
            return False, str(e)
        finally:
            if sock:
                try:
                    sock.close()
                except:
                    pass


class GateRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler for gate commands."""
    
    def log_message(self, format, *args):
        print(f"[HTTP] {args[0]}")
    
    def _send_json(self, status: int, data: dict):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())
    
    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "bt_addr": BT_DEVICE_ADDR})
        elif self.path == "/ping":
            success, response = send_bt_command("PING")
            self._send_json(200 if success else 500, {
                "success": success,
                "response": response
            })
        else:
            self._send_json(404, {"error": "Not found"})
    
    def do_POST(self):
        if self.path == "/unlock":
            # Read request body for actor info
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode() if content_length else "{}"
            try:
                data = json.loads(body) if body else {}
            except:
                data = {}
            
            actor = data.get("actor", "unknown")
            reason = data.get("reason", "manual")
            
            print(f"[Gate] Unlock request from {actor} ({reason})")
            success, response = send_bt_command("OPEN")
            
            self._send_json(200 if success else 500, {
                "success": success,
                "response": response,
                "actor": actor
            })
        else:
            self._send_json(404, {"error": "Not found"})
    
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


def main():
    print("=" * 50)
    print("  Defensys Gate Service")
    print("=" * 50)
    print(f"  BT Device: {BT_DEVICE_ADDR}")
    print(f"  BT Channel: {BT_CHANNEL}")
    print(f"  HTTP Port: {SERVICE_PORT}")
    print("=" * 50)
    
    # Test Bluetooth connection on startup
    print("\n[Startup] Testing Bluetooth connection...")
    success, response = send_bt_command("PING")
    if success:
        print(f"[Startup] ESP32 responded: {response}")
    else:
        print(f"[Startup] WARNING: Could not connect to ESP32: {response}")
        print("[Startup] Service will still start - ESP32 may connect later")
    
    # Start HTTP server
    server = HTTPServer(("0.0.0.0", SERVICE_PORT), GateRequestHandler)
    print(f"\n[Service] Listening on http://0.0.0.0:{SERVICE_PORT}")
    print("[Service] Endpoints:")
    print("  GET  /health  - Check service status")
    print("  GET  /ping    - Ping ESP32")
    print("  POST /unlock  - Unlock gate (body: {actor, reason})")
    print("\nPress Ctrl+C to stop\n")
    
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Service] Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
