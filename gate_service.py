#!/usr/bin/env python3
"""
Defensys Gate Service — persistent Bluetooth connection to ESP32.

Maintains a live RFCOMM socket at all times. Reconnects automatically
whenever the Pi or ESP32 reboots. All commands use the persistent socket.
"""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

BT_DEVICE_ADDR  = os.getenv("BT_DEVICE_ADDR", "40:91:51:FD:FC:F2")
BT_CHANNEL      = int(os.getenv("BT_CHANNEL", "1"))
BT_TIMEOUT      = float(os.getenv("BT_TIMEOUT", "6.0"))
SERVICE_PORT    = int(os.getenv("GATE_SERVICE_PORT", "5050"))
RECONNECT_DELAY = 3.0   # seconds between reconnect attempts
HEARTBEAT_SECS  = 30.0  # ping interval to detect silent drops
COOLDOWN        = 3.0   # minimum seconds between OPEN commands


class BTConnection:
    """Persistent, self-healing Bluetooth RFCOMM connection to the ESP32."""

    def __init__(self, addr: str, channel: int):
        self._addr       = addr
        self._channel    = channel
        self._sock       = None
        self._lock       = threading.Lock()
        self._connected  = False
        self._last_open  = 0.0
        self._stop       = False

        t = threading.Thread(target=self._connection_loop, daemon=True)
        t.start()

    # ------------------------------------------------------------------
    # Background connection loop
    # ------------------------------------------------------------------

    def _connect(self) -> bool:
        try:
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                              socket.BTPROTO_RFCOMM)
            s.settimeout(BT_TIMEOUT)
            s.connect((self._addr, self._channel))
            self._sock = s
            self._connected = True
            print(f"[BT] Connected to {self._addr}")
            return True
        except OSError as e:
            print(f"[BT] Connect failed: {e} — retrying in {RECONNECT_DELAY}s")
            return False

    def _disconnect(self):
        self._connected = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _connection_loop(self):
        """Runs forever: connect, heartbeat, reconnect on any failure."""
        while not self._stop:
            if not self._connected:
                with self._lock:
                    self._connect()
                if not self._connected:
                    time.sleep(RECONNECT_DELAY)
                continue

            # Send heartbeat ping to detect silent drops
            time.sleep(HEARTBEAT_SECS)
            if not self._connected:
                continue
            ok, resp = self._raw_send("PING")
            if not ok:
                print("[BT] Heartbeat failed — reconnecting")
                with self._lock:
                    self._disconnect()

    # ------------------------------------------------------------------
    # Send a command over the persistent socket
    # ------------------------------------------------------------------

    def _raw_send(self, command: str) -> tuple[bool, str]:
        """Must be called with _lock held (or during heartbeat)."""
        if not self._connected or not self._sock:
            return False, "Not connected"
        try:
            self._sock.settimeout(BT_TIMEOUT)
            self._sock.send(f"{command}\n".encode())
            data = self._sock.recv(64)
            return True, data.decode("utf-8", errors="ignore").strip()
        except OSError as e:
            self._disconnect()
            return False, str(e)

    def send(self, command: str, wait_connect: float = 8.0) -> tuple[bool, str]:
        """Send command, waiting up to wait_connect seconds for a connection."""
        # Enforce cooldown on OPEN
        if command == "OPEN":
            elapsed = time.time() - self._last_open
            if elapsed < COOLDOWN:
                return True, f"Cooldown ({COOLDOWN - elapsed:.1f}s left)"

        deadline = time.time() + wait_connect
        while time.time() < deadline:
            if self._connected:
                break
            time.sleep(0.2)
        else:
            return False, "ESP32 not connected"

        with self._lock:
            ok, resp = self._raw_send(command)

        if ok and command == "OPEN":
            self._last_open = time.time()

        if not ok:
            print(f"[BT] Send failed, reconnecting: {resp}")

        return ok, resp

    @property
    def connected(self) -> bool:
        return self._connected


# Singleton connection — created at module load
bt = BTConnection(BT_DEVICE_ADDR, BT_CHANNEL)


# ------------------------------------------------------------------
# HTTP server
# ------------------------------------------------------------------

class GateRequestHandler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        print(f"[HTTP] {args[0]}")

    def _json(self, status: int, data: dict):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok", "bt_addr": BT_DEVICE_ADDR,
                             "bt_connected": bt.connected})
        elif self.path == "/ping":
            ok, resp = bt.send("PING")
            self._json(200 if ok else 500, {"success": ok, "response": resp})
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/unlock":
            length = int(self.headers.get("Content-Length", 0))
            body   = self.rfile.read(length).decode() if length else "{}"
            try:
                data = json.loads(body)
            except Exception:
                data = {}
            actor  = data.get("actor", "unknown")
            reason = data.get("reason", "manual")
            print(f"[Gate] Unlock by {actor} ({reason})")
            ok, resp = bt.send("OPEN")
            self._json(200 if ok else 500,
                       {"success": ok, "response": resp, "actor": actor})
        else:
            self._json(404, {"error": "Not found"})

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
    print(f"  BT Device : {BT_DEVICE_ADDR}")
    print(f"  HTTP Port : {SERVICE_PORT}")
    print("  Auto-reconnect: ON (every 3s)")
    print("=" * 50)
    print("[Startup] Connecting to ESP32 (will retry until available)...")

    server = HTTPServer(("0.0.0.0", SERVICE_PORT), GateRequestHandler)
    print(f"[Service] Listening on http://0.0.0.0:{SERVICE_PORT}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[Service] Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
